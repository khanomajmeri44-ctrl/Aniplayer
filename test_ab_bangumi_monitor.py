import copy
import io
import json
import runpy
import tempfile
import threading
import types
import unittest
import urllib.error
import urllib.parse
from pathlib import Path
from unittest import mock

from legacy_playback_cases import LegacyPlaybackCases
from legacy_test_runtime import (
    attach_catalog_snapshot,
    bind_download_service,
    bind_playback_services,
    bind_subscription_service,
    bind_test_job_execution,
    bind_upload_execution,
    bind_upload_finalization,
    bind_upload_installation,
    bind_upload_planning,
    completed_background_workers,
    mod,
)


class CoreSafetyTests(LegacyPlaybackCases, unittest.TestCase):
    def test_stalled_download_settings_are_ignored_and_marked_deprecated(self):
        # Keep the legacy suite's entry point while the complete feature test
        # lives outside this oversized file.
        runpy.run_path(str(Path(__file__).with_name("tests") / "legacy_qb_queue_contract.py"))[
            "check_deprecated_qb_settings"
        ](self, mod)

    def test_ai_client_retries_without_rejected_temperature(self):
        client = mod.OpenAICompatClient(
            {
                "ai": {
                    "enabled": True,
                    "base_url": "https://api.example.test/v1",
                    "model": "kimi-k3",
                    "api_key": "secret",
                }
            }
        )
        requests = []

        def fake_request(body):
            requests.append(copy.deepcopy(body))
            if "temperature" in body:
                raise ValueError("AI HTTP 400: invalid temperature: only 1 is allowed for this model")
            return {"choices": [{"message": {"content": "pong"}}]}

        client._request_chat = fake_request

        result = client.test_chat()

        self.assertEqual(result["content"], "pong")
        self.assertEqual(len(requests), 2)
        self.assertEqual(requests[0]["temperature"], 0)
        self.assertNotIn("temperature", requests[1])

    def test_ai_client_does_not_retry_payment_or_auth_errors(self):
        client = mod.OpenAICompatClient(
            {
                "ai": {
                    "enabled": True,
                    "base_url": "https://api.example.test/v1",
                    "model": "model",
                    "api_key": "secret",
                }
            }
        )
        requests = []

        def fake_request(body):
            requests.append(copy.deepcopy(body))
            raise ValueError("AI HTTP 402: Insufficient Balance")

        client._request_chat = fake_request

        with self.assertRaisesRegex(ValueError, "Insufficient Balance"):
            client.test_chat()
        self.assertEqual(len(requests), 1)

    def test_non_admin_server_details_are_redacted(self):
        payload = {
            "items": [{
                "host_save_path": "/mnt/private/show",
                "rss_link": "https://mikan.example/private",
                "debug": {"path": "/tmp/internal"},
                "local": {"path": "/mnt/private/show", "paths": ["/mnt/private/show"]},
                "episode_statuses": [{"video_files": [{"index": 2, "name": "private-file.mkv", "size": 123}]}],
            }]
        }
        redacted = mod.redact_server_details(payload)
        item = redacted["items"][0]
        self.assertNotIn("host_save_path", item)
        self.assertNotIn("rss_link", item)
        self.assertNotIn("debug", item)
        self.assertNotIn("local", item)
        self.assertEqual(item["episode_statuses"][0]["video_files"], [{"index": 2, "size": 123}])
        self.assertIn("host_save_path", payload["items"][0])

    def test_official_airdate_has_a_full_day_grace_period(self):
        original_today = mod.today
        mod.today = lambda: mod.dt.date(2026, 7, 6)
        try:
            aired, upcoming, undated, metadata = mod.episode_air_sets(
                [
                    {"sort": 1, "airdate": "2026-07-05", "type": 0},
                    {"sort": 2, "airdate": "2026-07-06", "type": 0},
                    {"sort": 3, "airdate": "2026-07-07", "type": 0},
                ]
            )
        finally:
            mod.today = original_today
        self.assertEqual(aired, {1})
        self.assertEqual(upcoming, {2, 3})
        self.assertEqual(undated, set())
        self.assertEqual(metadata[2]["airdate"], "2026-07-06")

    def test_official_expected_count_does_not_shrink_to_current_aired_count(self):
        one_aired = [{"sort": 1, "airdate": "2026-07-01", "type": 0}]
        twelve_listed = [{"sort": number, "type": 0} for number in range(1, 13)]
        eight_listed = [{"sort": number, "type": 0} for number in range(1, 9)]

        self.assertEqual(mod.official_expected_count({"eps": 12, "total_episodes": 12}, twelve_listed, one_aired), 12)
        self.assertEqual(mod.official_expected_count({"eps": 8, "total_episodes": 9}, eight_listed, one_aired), 8)
        self.assertEqual(mod.official_expected_count({"eps": 0, "total_episodes": 12}, one_aired, one_aired), 12)
        self.assertEqual(mod.official_expected_count({}, [], one_aired), 1)

    def test_invalid_auth_store_does_not_allow_admin_recreation(self):
        with tempfile.TemporaryDirectory() as td:
            auth_path = Path(td) / "auth.json"
            auth_path.write_text("[]", encoding="utf-8")
            auth = mod.AuthStore(auth_path)

            self.assertTrue(auth.load_error)
            self.assertTrue(auth.has_users())
            self.assertEqual(auth.public_state().get("auth_error"), "auth store could not be loaded")
            with self.assertRaisesRegex(ValueError, "refuse to create"):
                auth.create_first_user("admin", "password123")

    def test_delete_user_rejects_self_and_last_admin_and_invalidates_login(self):
        with tempfile.TemporaryDirectory() as td:
            auth = mod.AuthStore(Path(td) / "auth.json")
            admin = auth.create_first_user("admin", "password123")
            viewer = auth.create_user("viewer", "viewer-password", ["monitor.view"])

            with self.assertRaisesRegex(ValueError, "当前登录账户"):
                auth.delete_user(str(admin["id"]), actor_id=str(admin["id"]))
            with self.assertRaisesRegex(ValueError, "最后一个管理员"):
                auth.delete_user(str(admin["id"]), actor_id=str(viewer["id"]))

            deleted = auth.delete_user(str(viewer["id"]), actor_id=str(admin["id"]))
            self.assertEqual(deleted["username"], "viewer")
            self.assertIsNone(auth.user_by_id(str(viewer["id"])))
            with self.assertRaisesRegex(ValueError, "用户名或密码错误"):
                auth.authenticate("viewer", "viewer-password")

    def test_invalid_cache_store_is_nonfatal(self):
        with tempfile.TemporaryDirectory() as td:
            cache_path = Path(td) / "cache.json"
            cache_path.write_text("[]", encoding="utf-8")
            cache = mod.JsonCache(cache_path)

            self.assertIsInstance(cache.data.get("subjects"), dict)
            self.assertIsNone(getattr(cache, "load_error", None))

    def test_env_helpers_fall_back_and_clamp(self):
        old_value = mod.os.environ.get("AB_MONITOR_WORKERS")
        try:
            mod.os.environ["AB_MONITOR_WORKERS"] = "not-a-number"
            self.assertEqual(mod.env_int("AB_MONITOR_WORKERS", 5, 1, 16), 5)
            mod.os.environ["AB_MONITOR_WORKERS"] = "999"
            self.assertEqual(mod.env_int("AB_MONITOR_WORKERS", 5, 1, 16), 16)
            mod.os.environ["AB_MONITOR_WORKERS"] = "-3"
            self.assertEqual(mod.env_int("AB_MONITOR_WORKERS", 5, 1, 16), 1)
        finally:
            if old_value is None:
                mod.os.environ.pop("AB_MONITOR_WORKERS", None)
            else:
                mod.os.environ["AB_MONITOR_WORKERS"] = old_value

    def test_ensure_under_download_root_rejects_escape_without_creating_parent(self):
        with tempfile.TemporaryDirectory() as td:
            root = Path(td) / "downloads"
            root.mkdir()
            settings = mod.Settings.from_env()
            settings.downloads_host = root
            outside = Path(td) / "outside" / "evil.mkv"

            with self.assertRaises(ValueError):
                mod.ensure_under_download_root(settings, outside)
            self.assertFalse(outside.parent.exists())

    def test_ensure_under_download_root_is_validation_only(self):
        with tempfile.TemporaryDirectory() as td:
            root = Path(td) / "downloads"
            root.mkdir()
            settings = mod.Settings.from_env()
            settings.downloads_host = root
            target = root / "Show" / "Episode 01.mkv"

            resolved = mod.ensure_under_download_root(settings, target)

            self.assertEqual(resolved, target.resolve())
            self.assertFalse(target.parent.exists())

    def test_qb_safe_save_path_falls_back_when_alias_mount_is_unavailable(self):
        with tempfile.TemporaryDirectory() as td:
            root = Path(td) / "downloads"
            root.mkdir()
            settings = mod.Settings.from_env()
            settings.downloads_host = root
            save_path = "/downloads/女主角？圣女？不，我是亲役女仆（自豪）！/Season 1"

            old_symlink = mod.os.symlink
            old_bind_mount_alias = mod.bind_mount_alias
            try:
                def fail_symlink(*_args, **_kwargs):
                    raise OSError(mod.errno.EPERM, "operation not permitted")

                mod.os.symlink = fail_symlink
                mod.bind_mount_alias = lambda *_args, **_kwargs: False

                resolved = mod.qb_safe_save_path(settings, save_path)
            finally:
                mod.os.symlink = old_symlink
                mod.bind_mount_alias = old_bind_mount_alias

            self.assertEqual(resolved, save_path)
            self.assertTrue((root / "女主角？圣女？不，我是亲役女仆（自豪）！" / "Season 1").is_dir())

    def test_manual_upload_marks_complete_even_when_old_qb_task_is_incomplete(self):
        with tempfile.TemporaryDirectory() as td:
            root = Path(td)
            target = root / "Show S01E01.mkv"
            target.write_bytes(b"x" * 4096)
            qb = {
                str(target): {
                    "hash": "a" * 40,
                    "progress": 0.25,
                    "content_path": str(target),
                    "size": 4096,
                }
            }
            manual = {
                mod.manual_upload_key(target): {
                    "size": 4096,
                    "filename": target.name,
                }
            }

            result = mod.scan_files(root, qb, manual)

            self.assertEqual(len(result["files"]), 1)
            entry = result["files"][0]
            self.assertTrue(entry["completed"])
            self.assertTrue(entry["manual_upload"])
            self.assertTrue(entry["manual_upload_pending_qb"])
            self.assertEqual(result["completed_video_count"], 1)

    def test_rss_source_before_official_air_keeps_upcoming_grace_state(self):
        statuses, _numbering = mod.build_episode_statuses(
            expected_count=1,
            main_episodes=[{"sort": 1, "type": 0, "airdate": "2099-01-01", "name": "Episode 1"}],
            local={"files": []},
            qb_related=[],
            related_torrents=[],
            rss_sources=[
                {
                    "episode": 1,
                    "name": "Early stream - 01",
                    "url": "https://example.invalid/0937c9.torrent",
                    "hash": "0" * 40,
                    "source_type": "rss",
                }
            ],
        )

        self.assertEqual(statuses[0]["episode"], 1)
        self.assertEqual(statuses[0]["status"], "upcoming")
        self.assertFalse(statuses[0]["can_retry_download"])

    def test_later_season_outlier_does_not_leak_into_complete_first_season(self):
        official = [
            {"sort": episode, "ep": episode, "type": 0, "airdate": "2024-01-01"}
            for episode in range(1, 13)
        ]
        local = {
            "files": [
                {
                    "episode": episode,
                    "name": f"Hyakkano S01E{episode:02d}.mkv",
                    "kind": "video",
                    "size": 300_000_000,
                    "completed": True,
                }
                for episode in range(1, 13)
            ]
        }
        later_task = {
            "hash": "4" * 40,
            "name": "[LoliHouse] Hyakkano - 28 [1080p].mkv",
            "content_path": "/downloads/Hyakkano/Season 1/Hyakkano - 28.mkv",
            "state": "queuedDL",
            "progress": 0,
            "size": 1_000_000_000,
        }

        statuses, numbering = mod.build_episode_statuses(
            expected_count=12,
            main_episodes=official,
            local=local,
            qb_related=[later_task],
            related_torrents=[],
            rss_sources=[],
        )

        self.assertFalse(numbering["global"])
        self.assertEqual([row["episode"] for row in statuses], list(range(1, 13)))

    def test_global_numbered_third_season_keeps_its_official_range(self):
        official = [
            {"sort": episode, "ep": episode, "type": 0, "airdate": "2026-01-01"}
            for episode in range(25, 37)
        ]
        statuses, numbering = mod.build_episode_statuses(
            expected_count=12,
            main_episodes=official,
            local={"files": []},
            qb_related=[
                {
                    "hash": "4" * 40,
                    "name": "[LoliHouse] Hyakkano - 28 [1080p].mkv",
                    "state": "queuedDL",
                    "progress": 0,
                    "size": 1_000_000_000,
                }
            ],
            related_torrents=[],
            rss_sources=[],
        )

        by_episode = {row["episode"]: row for row in statuses}
        self.assertFalse(numbering["global"])
        self.assertEqual(sorted(by_episode), list(range(25, 37)))
        self.assertEqual(by_episode[28]["status"], "downloading")

    def test_interrupted_upload_does_not_pause_or_touch_qb_task(self):
        with tempfile.TemporaryDirectory() as td:
            root = Path(td) / "downloads"
            root.mkdir()
            settings = mod.Settings.from_env()
            settings.downloads_host = root
            torrent_hash = "a" * 40

            class FakeQb:
                def __init__(self):
                    self.calls = []

                def torrents(self):
                    return [
                        {
                            "hash": torrent_hash,
                            "name": "Test - 01",
                            "content_path": str(root / "Test" / "01.mkv"),
                            "size": 10,
                        }
                    ]

                def pause(self, value):
                    self.calls.append(("pause", value))

                def resume(self, value):
                    self.calls.append(("resume", value))

            monitor = mod.Monitor.__new__(mod.Monitor)
            monitor.settings = settings
            monitor.qb = FakeQb()
            bind_upload_execution(monitor)

            with self.assertRaises(OSError):
                monitor.upload_for_torrent(
                    torrent_hash=torrent_hash,
                    filename="01.mkv",
                    content_length=10,
                    stream=io.BytesIO(b"abc"),
                )

            self.assertNotIn(("pause", torrent_hash), monitor.qb.calls)
            self.assertNotIn(("resume", torrent_hash), monitor.qb.calls)

    def test_json_cache_concurrent_set_keeps_all_sections(self):
        with tempfile.TemporaryDirectory() as td:
            cache = mod.JsonCache(Path(td) / "cache.json")

            def worker(index):
                cache.set("subjects", str(index), {"value": index})

            threads = [threading.Thread(target=worker, args=(index,)) for index in range(25)]
            for thread in threads:
                thread.start()
            for thread in threads:
                thread.join()

            self.assertEqual(len(cache.data["subjects"]), 25)
            saved = json.loads((Path(td) / "cache.json").read_text(encoding="utf-8"))
            self.assertEqual(len(saved["subjects"]), 25)

    def test_torrent_metadata_is_reused_between_preflight_and_upload(self):
        with tempfile.TemporaryDirectory() as td:
            settings = mod.Settings.from_env()
            cache = mod.JsonCache(Path(td) / "cache.json")
            client = mod.RssClient(settings, cache)
            torrent_data = b"d4:infod4:name4:demoee"

            class FakeOpener:
                def __init__(self):
                    self.calls = 0

                def open(self, _request, timeout=None):
                    del timeout
                    self.calls += 1
                    return io.BytesIO(torrent_data)

                def open_public(self, _request, timeout=None, pin_target=None):
                    # 钉扎语义由 test_rss_pinned_transport 独立回归; 本用例
                    # 只断言元数据复用, 直通回放。
                    return self.open(_request, timeout=timeout)

            opener = FakeOpener()
            client.opener = opener
            url = "https://mikanani.me/Download/demo.torrent"

            self.assertEqual(client.fetch_bytes(url), torrent_data)
            self.assertEqual(client.fetch_bytes(url), torrent_data)
            self.assertEqual(opener.calls, 1)

    def test_mikan_calendar_can_return_expired_cache_without_network(self):
        with tempfile.TemporaryDirectory() as td:
            settings = mod.Settings.from_env()
            settings.cache_ttl_seconds = 1
            settings.static_dir = Path(td) / "static"
            cache = mod.JsonCache(Path(td) / "cache.json")
            cache.set(
                "mikan_calendar",
                "home",
                {
                    "generated_at": "old",
                    "labels": mod.MIKAN_DAY_LABELS,
                    "counts": {"Fri": 1},
                    "days": {
                        key: (
                            [
                                {
                                    "id": 123,
                                    "title": "Cached Show",
                                    "cover": "https://mikanani.me/images/cached.webp",
                                }
                            ]
                            if key == "Fri"
                            else []
                        )
                        for key in mod.MIKAN_DAY_MAP
                    },
                },
            )
            cache.data["mikan_calendar"]["home"]["ts"] = 0
            client = mod.MikanClient(settings, cache, mod.BangumiClient(settings, cache))

            def fail_request(_url):
                raise AssertionError("network should not be used for stale cache")

            client._request_text = fail_request

            payload = client.calendar(day="Fri", allow_stale=True)

            self.assertTrue(payload["cache_stale"])
            self.assertEqual(payload["count"], 1)
            self.assertEqual(payload["items"][0]["title"], "Cached Show")

    def test_interactive_mikan_request_bypasses_background_throttle_delay(self):
        with tempfile.TemporaryDirectory() as td:
            settings = mod.Settings.from_env()
            cache = mod.JsonCache(Path(td) / "cache.json")
            client = mod.MikanClient(settings, cache, mod.BangumiClient(settings, cache))
            client.last_request_at = mod.time.time()
            started = mod.time.monotonic()
            client._throttle(priority=True)
            self.assertLess(mod.time.monotonic() - started, 0.1)

    def test_mikan_detail_hydrates_rating_from_cached_subject_without_network(self):
        with tempfile.TemporaryDirectory() as td:
            settings = mod.Settings.from_env()
            cache = mod.JsonCache(Path(td) / "cache.json")
            cache.set(
                "mikan_detail",
                "123",
                {
                    "id": 123,
                    "title": "Cached Show",
                    "bangumi": {"id": 456, "rating_score": None, "rating_total": None},
                    "groups": [],
                },
            )
            cache.set(
                "subjects",
                "456",
                {
                    "id": 456,
                    "name": "Cached Show",
                    "name_cn": "缓存番剧",
                    "rating": {"score": 7.6, "total": 321, "rank": 100},
                },
            )
            client = mod.MikanClient(settings, cache, mod.BangumiClient(settings, cache))
            client.bgm.request_json = mock.Mock(side_effect=AssertionError("network should not be used"))

            payload = client.detail(123)

            self.assertEqual(payload["bangumi"]["rating_score"], 7.6)
            self.assertEqual(payload["bangumi"]["rating_total"], 321)
            client.bgm.request_json.assert_not_called()
            self.assertEqual(
                cache.get_any("mikan_detail", "123")["bangumi"]["rating_score"],
                7.6,
            )

    def test_explicit_mikan_season_identity_overrides_ab_fallback(self):
        self.assertEqual(mod.season_identity_from_title("超超超超超喜欢你的100个女朋友 第三季"), {
            "season": 3,
            "season_raw": "第三季",
            "series_title": "超超超超超喜欢你的100个女朋友",
        })
        self.assertEqual(mod.season_identity_from_title("Demo 3rd Season")["season"], 3)
        self.assertEqual(mod.season_identity_from_title("Demo Season 04")["season"], 4)
        self.assertEqual(mod.season_identity_from_title("Demo S05")["season"], 5)
        self.assertIsNone(mod.season_identity_from_title("超超超超超喜欢你的100个女朋友"))

        monitor = object.__new__(mod.Monitor)
        monitor.default_downloader_path = lambda: "/downloads"
        bind_subscription_service(monitor)
        prepared = monitor.prepare_ab_bangumi_data(
            {
                "official_title": "超超超超超喜欢你的100个女朋友",
                "title_raw": "Hyakkano",
                "season": 1,
                "season_raw": "",
            },
            {
                "title": "超超超超超喜欢你的100个女朋友 第三季",
                "cover": "https://example.invalid/cover.jpg",
            },
            {
                "name": "LoliHouse",
                "rss_url": "https://mikanani.me/RSS/Bangumi?bangumiId=3997&subgroupid=370",
            },
            [],
        )

        self.assertEqual(prepared["official_title"], "超超超超超喜欢你的100个女朋友 第三季")
        self.assertEqual(prepared["season"], 3)
        self.assertEqual(prepared["season_raw"], "第三季")
        self.assertEqual(
            prepared["save_path"],
            "/downloads/超超超超超喜欢你的100个女朋友/Season 3",
        )

    def test_login_failure_rate_limit_and_clear(self):
        handler = object.__new__(mod.Handler)
        handler.client_address = ("203.0.113.5", 12345)
        mod.Handler.login_failures = {}

        for _ in range(mod.Handler.LOGIN_LIMIT):
            self.assertFalse(handler.login_rate_limited("demo"))
            handler.record_login_failure("demo")

        self.assertTrue(handler.login_rate_limited("demo"))
        handler.clear_login_failures("demo")
        self.assertFalse(handler.login_rate_limited("demo"))

    def test_local_episode_alias_mapping_from_resource_titles(self):
        aliases = mod.local_episode_aliases_from_texts(
            [
                "[Group] Tensei Shitara Slime Datta Ken 4th Season - 11(83)",
                "[Group] Tensei Shitara Slime Datta Ken 4th Season - 12（84）",
            ]
        )
        local = {
            11: [{"episode": 11, "name": "S04E11.mkv", "kind": "video"}],
            12: [{"episode": 12, "name": "S04E12.mkv", "kind": "video"}],
        }
        remapped = mod.remap_local_season_episode_aliases(local, set(), aliases)

        self.assertIn(83, remapped)
        self.assertIn(84, remapped)
        self.assertNotIn(11, remapped)
        self.assertEqual(remapped[83][0]["episode_alias"], 11)

    def test_episode_parser_prefers_explicit_cumulative_alias(self):
        self.assertEqual(
            mod.extract_episode_number(
                "[Group] Tensei Shitara Slime Datta Ken 4th Season - 11(83) [1080P][CHS].mkv"
            ),
            83,
        )
        self.assertEqual(
            mod.extract_episode_number(
                "[Group] Tensei Shitara Slime Datta Ken 4th Season - 12（84） [1080P][CHS].mkv"
            ),
            84,
        )
        self.assertEqual(mod.extract_episode_number("[Group] Demo - 01 (10bit) [1080P].mkv"), 1)

    def test_episode_statuses_merge_local_qb_and_torrent_season_aliases(self):
        statuses, _summary = mod.build_episode_statuses(
            expected_count=13,
            main_episodes=[
                {"sort": number, "ep": number, "airdate": "2026-01-01"}
                for number in range(73, 86)
            ],
            local={
                "files": [
                    {
                        "episode": 12,
                        "name": "Tensei Shitara Slime Datta Ken 4th Season S04E12.mkv",
                        "kind": "video",
                        "size": 400_000_000,
                    }
                ]
            },
            qb_related=[
                {
                    "name": "Tensei Shitara Slime Datta Ken 4th Season - 12(84)",
                    "progress": 1.0,
                    "size": 400_000_000,
                    "completed": 400_000_000,
                }
            ],
            related_torrents=[
                {
                    "id": 1,
                    "name": "Tensei Shitara Slime Datta Ken 4th Season - 11(83) [1080P]",
                    "url": "https://example.invalid/83.torrent",
                },
                {
                    "id": 2,
                    "name": "Tensei Shitara Slime Datta Ken 4th Season - 12(84) [1080P]",
                    "url": "https://example.invalid/84.torrent",
                },
            ],
            rss_sources=[],
        )

        by_episode = {row["episode"]: row for row in statuses}
        self.assertNotIn(11, by_episode)
        self.assertNotIn(12, by_episode)
        self.assertIn(83, by_episode)
        self.assertIn(84, by_episode)
        self.assertTrue(by_episode[84]["local_files"])

    def test_initial_episode_sources_start_from_head_not_latest(self):
        items = [
            {
                "episode": episode,
                "name": f"[Group] Test Show - {episode:02d} [1080P][CHS].mp4",
                "url": f"https://example.invalid/{episode}.torrent",
                "hash": f"{episode:040d}"[-40:],
            }
            for episode in (1, 2, 3, 12)
        ]

        selected, debug = mod.initial_episode_sources(
            items,
            "1080p 及以上；优先简体中文字幕；避免合集或生肉。",
            [],
            limit=3,
        )

        self.assertEqual(debug["start_episode"], 1)
        self.assertEqual([item["episode"] for item in selected], [1, 2, 3])
        self.assertNotIn(12, [item["episode"] for item in selected])

    def test_initial_sources_keep_simplified_primary_and_fallback_per_episode(self):
        monitor = mod.Monitor.__new__(mod.Monitor)
        from backend.ab_monitor.subscriptions.selection import SubscriptionSelectionService
        monitor.subscription_selection = SubscriptionSelectionService(
            requirements=lambda: {}, prompt=lambda: None, filters=lambda: [],
            rss_rows=lambda: [], bangumi_rows=lambda: [], feed=lambda *a, **k: [], model=lambda: None)
        partial_simplified = [
            {
                "episode": episode,
                "name": f"[Partial] Demo - {episode:02d} [1080P][CHS].mkv",
                "url": f"https://example.invalid/partial-{episode}.torrent",
                "hash": f"{episode:040d}"[-40:],
            }
            for episode in range(1, 8)
        ]
        complete_traditional = [
            {
                "episode": episode,
                "name": f"[Complete] Demo - {episode:02d} [1080P][CHT].mkv",
                "url": f"https://example.invalid/complete-{episode}.torrent",
                "hash": f"{episode + 100:040d}"[-40:],
            }
            for episode in range(1, 13)
        ]
        complete_traditional.append(
            {
                "episode": None,
                "name": "[Complete] Demo - 01-12 [1080P][CHT][Batch].mkv",
                "url": "https://example.invalid/batch.torrent",
                "hash": "f" * 40,
                "is_collection": True,
            }
        )

        partial = monitor.score_group_items(
            {"id": 370, "name": "LoliHouse"},
            partial_simplified,
            "1080p or higher; Simplified Chinese preferred; Traditional Chinese acceptable",
            [],
        )
        complete = monitor.score_group_items(
            {"id": 181, "name": "Fallback"},
            complete_traditional,
            "1080p or higher; Simplified Chinese preferred; Traditional Chinese acceptable",
            [],
        )
        partial["group"] = {"id": 370, "name": "LoliHouse", "rss_url": "https://example.invalid/loli.xml"}
        complete["group"] = {"id": 181, "name": "Fallback", "rss_url": "https://example.invalid/fallback.xml"}
        partial["items"] = partial_simplified
        complete["items"] = complete_traditional

        self.assertEqual(partial["initial_episode_count"], 7)
        self.assertEqual(complete["initial_episode_count"], 12)
        self.assertGreater(partial["score"], complete["score"])

        selected, debug = monitor.initial_sources_across_candidates(
            [partial, complete],
            "1080p or higher; Simplified Chinese preferred; Traditional Chinese acceptable",
            [],
            preferred_group_id=370,
        )

        self.assertEqual([item["episode"] for item in selected], list(range(1, 13)))
        self.assertTrue(all(item["group_name"] == "LoliHouse" for item in selected[:7]))
        self.assertTrue(all(item["group_name"] == "Fallback" for item in selected[7:]))
        self.assertEqual(
            debug["selected_groups"],
            [
                {"group_id": 370, "group_name": "LoliHouse", "episodes": list(range(1, 8))},
                {"group_id": 181, "group_name": "Fallback", "episodes": list(range(8, 13))},
            ],
        )

    def test_episode_parser_handles_version_suffix_without_v2_false_match(self):
        self.assertEqual(
            mod.extract_episode_number("[Haruhana] Kaoru Hana wa Rin to Saku - 10v2 [WebRip][1080p][CHT_JPN].mkv"),
            10,
        )
        self.assertEqual(
            mod.extract_episode_number("[Haruhana] Kaoru Hana wa Rin to Saku - 02v2 [WebRip][1080p][CHS_JPN].mkv"),
            2,
        )
        self.assertEqual(
            mod.extract_episode_number("[Haruhana] Kaoru Hana wa Rin to Saku - 10 [WebRip][HEVC-10bit 1080p][CHT_JPN].mkv"),
            10,
        )

    def test_episode_parser_prefers_release_number_and_ignores_crc_suffix(self):
        samples = {
            "[RH] Mangaka-san to Assistant-san - 03 [68AFE1DD].mkv": 3,
            "[RH] Mangaka-san to Assistant-san - 10 [368B6103].mkv": 10,
            "[RH] Mangaka-san to Assistant-san - 12 [61C97FE7].mkv": 12,
        }
        for title, expected in samples.items():
            self.assertEqual(mod.extract_episode_number(title), expected, title)
        self.assertIsNone(mod.extract_episode_number("[Group] Demo [68AFE1DD][HEVC-10bit][1080P].mkv"))

    def test_qb_multifile_progress_overrides_preallocated_nas_size(self):
        with tempfile.TemporaryDirectory() as td:
            root = Path(td)
            video = root / "Show" / "Pack" / "Show - 03 [68AFE1DD].mkv"
            video.parent.mkdir(parents=True)
            video.write_bytes(b"x" * (3 * 1024 * 1024))
            settings = mod.Settings.from_env()
            settings.downloads_host = root
            parent = {
                "hash": "a" * 40,
                "name": "Show complete pack",
                "state": "forcedDL",
                "progress": 0.1,
                "save_path": "/downloads/Show",
                "content_path": "/downloads/Show/Pack",
            }
            children = mod.qb_file_entries(
                settings,
                parent,
                [{"index": 0, "name": "Pack/Show - 03 [68AFE1DD].mkv", "size": video.stat().st_size, "progress": 0.1}],
            )
            scanned = mod.scan_files(root / "Show", {children[0]["_host_path"]: children[0]}, {})
            self.assertEqual(scanned["episodes"], [])
            self.assertFalse(scanned["files"][0]["completed"])
            self.assertEqual(scanned["files"][0]["episode"], 3)

            children[0]["progress"] = 1.0
            children[0]["completed"] = video.stat().st_size
            completed = mod.scan_files(root / "Show", {children[0]["_host_path"]: children[0]}, {})
            self.assertEqual(completed["episodes"], [3])

    def test_qb_multifile_children_drive_per_episode_download_status(self):
        parent = {
            "hash": "b" * 40,
            "name": "Show complete pack",
            "state": "forcedDL",
            "progress": 0.1,
            "size": 300,
            "completed": 30,
            "_file_entries": [
                {
                    "hash": "b" * 40,
                    "name": "Show - 03 [68AFE1DD].mkv",
                    "content_path": "/downloads/Show/Pack/Show - 03 [68AFE1DD].mkv",
                    "state": "forcedDL",
                    "progress": 0.1,
                    "size": 100,
                    "completed": 10,
                }
            ],
        }
        statuses, _numbering = mod.build_episode_statuses(
            12,
            [],
            {"files": []},
            [parent],
            [],
            [],
        )
        episode = next(item for item in statuses if item["episode"] == 3)
        self.assertEqual(episode["status"], "downloading")
        self.assertEqual(episode["qb_tasks"][0]["name"], "Show - 03 [68AFE1DD].mkv")

    def test_qb_progress_uses_ratio_when_completed_bytes_lag(self):
        progress = mod.aggregate_qb_progress(
            [
                {
                    "size": 1_000_000,
                    "completed": 0,
                    "progress": 0.25,
                    "dlspeed": 25_000,
                }
            ]
        )

        self.assertEqual(progress["ratio"], 0.25)
        self.assertEqual(progress["completed_size"], 250_000)
        self.assertEqual(progress["download_speed"], 25_000)
        self.assertEqual(progress["eta_seconds"], 30)

    def test_completed_local_upload_suppresses_stale_active_qb_from_item_status(self):
        stale = {"hash": "a" * 40, "state": "queuedDL", "progress": 0.03}
        active = mod.unresolved_active_qb(
            [stale, {"hash": "b" * 40, "state": "downloading", "progress": 0.5}],
            [
                {
                    "episode": 28,
                    "status": "complete",
                    "completed_files": 1,
                    "qb_tasks": [stale],
                }
            ],
        )

        self.assertEqual([task["hash"] for task in active], ["b" * 40])
        self.assertEqual(
            mod.completed_local_qb_hashes(
                [{"completed_files": 1, "qb_tasks": [stale]}]
            ),
            {"a" * 40},
        )

    def test_qb_remains_active_when_complete_episode_has_no_local_file(self):
        checking = {"hash": "c" * 40, "state": "checkingDL", "progress": 0.2}

        self.assertEqual(
            mod.unresolved_active_qb(
                [checking],
                [{"status": "complete", "completed_files": 0, "qb_tasks": [checking]}],
            ),
            [checking],
        )

    def test_auto_variant_filters_exclude_lower_language_variants_when_chs_selected(self):
        items = [
            {
                "episode": 1,
                "name": "[Haruhana] Demo - 01 [WebRip][HEVC-10bit 1080p][CHS_JPN].mkv",
                "url": "https://example.invalid/chs.torrent",
                "hash": "1" * 40,
            },
            {
                "episode": 1,
                "name": "[Haruhana] Demo - 01 [WebRip][HEVC-10bit 1080p][CHT_JPN].mkv",
                "url": "https://example.invalid/cht.torrent",
                "hash": "2" * 40,
            },
            {
                "episode": 1,
                "name": "[Haruhana] Demo - 01 [WebRip][HEVC-10bit 1080p][CHI_JPN].mkv",
                "url": "https://example.invalid/chi.torrent",
                "hash": "3" * 40,
            },
        ]

        selected, _debug = mod.initial_episode_sources(items, "1080p or higher; Chinese subtitles")
        filters = mod.auto_variant_filters_for_selected_sources(items, selected)

        self.assertEqual(selected[0]["hash"], "1" * 40)
        self.assertTrue(any("CHI" in item and "CHT" in item for item in filters))
        self.assertTrue(any(mod.filter_matches_title(items[1]["name"], item_filter) for item_filter in filters))
        self.assertTrue(any(mod.filter_matches_title(items[2]["name"], item_filter) for item_filter in filters))
        self.assertFalse(any(mod.filter_matches_title(items[0]["name"], item_filter) for item_filter in filters))

    def test_auto_variant_filters_handle_chinese_language_markers(self):
        items = [
            {
                "episode": 1,
                "name": "[Haruhana] Demo - 01 [WebRip][HEVC-10bit 1080p][简日内嵌].mkv",
                "url": "https://example.invalid/chs.torrent",
                "hash": "1" * 40,
            },
            {
                "episode": 1,
                "name": "[Haruhana] Demo - 01 [WebRip][HEVC-10bit 1080p][简繁日内封].mkv",
                "url": "https://example.invalid/chi.torrent",
                "hash": "2" * 40,
            },
            {
                "episode": 1,
                "name": "[Haruhana] Demo - 01 [WebRip][HEVC-10bit 1080p][繁日内嵌].mkv",
                "url": "https://example.invalid/cht.torrent",
                "hash": "3" * 40,
            },
        ]

        selected, _debug = mod.initial_episode_sources(items, "1080p or higher; Chinese subtitles")
        filters = mod.auto_variant_filters_for_selected_sources(items, selected)

        self.assertEqual(selected[0]["hash"], "1" * 40)
        self.assertEqual(mod.title_language_variant(items[1]["name"]), "chi")
        self.assertTrue(any(mod.filter_matches_title(items[1]["name"], item_filter) for item_filter in filters))
        self.assertTrue(any(mod.filter_matches_title(items[2]["name"], item_filter) for item_filter in filters))
        self.assertFalse(any(mod.filter_matches_title(items[0]["name"], item_filter) for item_filter in filters))

    def test_auto_variant_filters_prefer_gb_over_big5(self):
        items = [
            {
                "episode": 1,
                "name": "[Group][Demo][01][GB][1080P]",
                "url": "https://example.invalid/gb.torrent",
            },
            {
                "episode": 1,
                "name": "[Group][Demo][01][BIG5][1080P]",
                "url": "https://example.invalid/big5.torrent",
            },
        ]

        selected, _debug = mod.initial_episode_sources(
            items,
            "1080p or higher; Simplified Chinese preferred; Traditional Chinese acceptable",
            [],
        )
        filters = mod.auto_variant_filters_for_selected_sources(items, selected)

        self.assertEqual(selected[0]["name"], items[0]["name"])
        self.assertEqual(mod.title_language_variant(selected[0]["name"]), "chs")
        self.assertIn("BIG5", filters)
        self.assertTrue(any(mod.filter_matches_title(items[1]["name"], item_filter) for item_filter in filters))
        self.assertFalse(any(mod.filter_matches_title(items[0]["name"], item_filter) for item_filter in filters))

    def test_initial_downloads_dedupe_same_episode_before_submit(self):
        monitor = mod.Monitor.__new__(mod.Monitor)
        sources = [
            {
                "episode": 1,
                "name": "[Haruhana] Demo - 01 [WebRip][HEVC-10bit 1080p][繁日内嵌].mkv",
                "url": "https://example.invalid/cht.torrent",
                "hash": "2" * 40,
            },
            {
                "episode": 1,
                "name": "[Haruhana] Demo - 01 [WebRip][HEVC-10bit 1080p][简日内嵌].mkv",
                "url": "https://example.invalid/chs.torrent",
                "hash": "1" * 40,
            },
        ]

        bind_download_service(monitor)
        result = monitor.ensure_initial_downloads(sources, "/downloads/Demo/Season 1", dry_run=True)

        self.assertEqual(result["submitted_count"], 1)
        self.assertEqual(result["deduped_source_count"], 1)
        self.assertEqual(result["submitted"][0]["hash"], "1" * 40)

    def test_underscore_episode_ranges_are_collections(self):
        for title in (
            "[TSDM][Mangaka_san_to_Assistant-san_to][01_12][1080P][MKV]",
            "[TSDM][Mangaka_san_to_Assistant-san_to][09_10][1080P][MKV]",
        ):
            self.assertTrue(mod.is_collection_title(title))
            self.assertIsNone(mod.extract_rss_episode_number(title))
        self.assertFalse(mod.is_collection_title("[Group] Demo - 10 [CHT_JPN][1080P].mkv"))

    def test_rss_episode_parser_handles_legacy_end_and_language_suffixes(self):
        samples = {
            "[Group] 漫画家和助手 [12 END] [720P][GB].mp4": 12,
            "[Group] 漫画家与助手 12 GB MP4_720P": 12,
            "【极影字幕社】漫画家与助手 11v2 GB MP4_720P": 11,
            "[Group] Demo 第11话 [1080P][CHS]": 11,
            "[Group] Demo E13 END [1920x1080]": 13,
        }
        for title, episode in samples.items():
            self.assertEqual(mod.extract_rss_episode_number(title), episode, title)
        for title in ("[Group] Demo OVA04 [1080P]", "[Group] Demo [HEVC-10bit][1080P]"):
            self.assertIsNone(mod.extract_rss_episode_number(title), title)
        self.assertEqual(mod.extract_rss_episode_label("[Group] Demo E11.5 [1080P]"), "11.5")

    def test_rss_episode_span_is_exposed_without_binding_pack_to_single_episode(self):
        title = "[TSDM][Mangaka_san_to_Assistant-san_to][09_10][1080P][MKV]"
        self.assertEqual(mod.extract_rss_episode_span(title), (9, 10))
        self.assertTrue(mod.is_collection_title(title))
        self.assertIsNone(mod.extract_rss_episode_number(title))

    def test_single_episode_rss_maps_unnumbered_movie_without_mapping_collections(self):
        movie = {
            "name": "[Group] Movie Title [BDRip 1080p HEVC-10bit][简繁内封字幕]",
            "episode": None,
            "episode_label": None,
            "episode_kind": "tv",
            "is_collection": False,
            "url": "https://example.invalid/movie.torrent",
        }
        collection = {
            "name": "[Group] Movie Collection [01-02]",
            "episode": None,
            "episode_kind": "tv",
            "is_collection": True,
            "url": "https://example.invalid/collection.torrent",
        }
        client = mod.RssClient.__new__(mod.RssClient)
        client.registered_purpose = lambda _url: "general"
        client.feed_items = lambda _url, force_refresh=False, **_kwargs: [movie, collection]

        sources = client.single_episode_sources(
            {"id": 43, "rss_link": "https://example.invalid/rss", "filter": "720p,480p"}
        )

        self.assertEqual(len(sources), 1)
        self.assertEqual(sources[0]["episode"], 1)
        self.assertEqual(sources[0]["episode_label"], "1")
        self.assertTrue(sources[0]["episode_inferred_from_single_release"])
        self.assertEqual(sources[0]["bangumi_id"], 43)

    def test_replacement_maps_one_unnumbered_movie_release_to_episode_one(self):
        monitor = mod.Monitor.__new__(mod.Monitor)
        item = {
            "name": "[NEST] Movie: Our Time [CR WEB-DL 1080p AVC AAC][CHS_CHT]",
            "episode": None,
            "episode_label": None,
            "is_collection": False,
            "url": "https://example.invalid/movie.torrent",
            "magnet": "magnet:?xt=urn:btih:" + "a" * 40,
        }

        class FakeRss:
            def feed_items(self, _url, force_refresh=False, *, purpose="general"):
                self.force_refresh = force_refresh
                return [item]

        monitor.rss = FakeRss()
        bind_download_service(monitor)
        matched, debug = monitor.replacement_sources(
            {"id": 32},
            {"id": 1252, "name": "Nesuto", "rss_url": "https://example.invalid/rss"},
            [1],
            [],
            total_episodes=1,
        )

        self.assertEqual(matched[1]["episode"], 1)
        self.assertEqual(matched[1]["episode_label"], "1")
        self.assertTrue(matched[1]["episode_inferred_from_single_release"])
        self.assertTrue(debug["single_release_inferred"])

    def test_replacement_does_not_map_unnumbered_release_for_multi_episode_show(self):
        monitor = mod.Monitor.__new__(mod.Monitor)

        class FakeRss:
            def feed_items(self, _url, force_refresh=False, *, purpose="general"):
                return [{
                    "name": "[Group] Unnumbered TV release [1080p]",
                    "episode": None,
                    "is_collection": False,
                    "url": "https://example.invalid/show.torrent",
                }]

        monitor.rss = FakeRss()
        bind_download_service(monitor)
        matched, debug = monitor.replacement_sources(
            {"id": 33},
            {"id": 370, "name": "Group", "rss_url": "https://example.invalid/rss"},
            [1],
            [],
            total_episodes=12,
        )

        self.assertEqual(matched, {})
        self.assertFalse(debug["single_release_inferred"])

    def test_truncated_rss_recovers_complete_items_with_malformed_ampersand(self):
        settings = mod.Settings.from_env()
        rss = mod.RssClient(settings, mod.JsonCache(Path(tempfile.mkdtemp()) / "cache.json"))
        first_hash = "a" * 40
        second_hash = "b" * 40
        raw = f"""<?xml version="1.0" encoding="utf-8"?>
        <rss><channel>
          <item><title>[Group] Manga & Assistant [12 END] [GB]</title>
            <enclosure url="https://mikanani.me/Download/{first_hash}.torrent" /></item>
          <item><title>[Group] Manga [09_10] [GB]</title>
            <enclosure url="https://mikanani.me/Download/{second_hash}.torrent" /></item>
          <item><title>cut off""".encode()

        items = rss.parse_feed(raw)

        self.assertEqual(len(items), 2)
        self.assertEqual(items[0]["episode"], 12)
        self.assertEqual((items[1]["episode_start"], items[1]["episode_end"]), (9, 10))
        self.assertTrue(items[1]["is_collection"])





    def test_monitor_serializes_distinct_subscription_writes_and_keeps_exact_rss_idempotent(self):
        monitor = mod.Monitor.__new__(mod.Monitor)
        monitor.subscription_lock = threading.RLock()
        persisted_urls: dict[str, dict[str, object]] = {}
        active_writes = 0
        max_active_writes = 0
        write_guard = threading.Lock()

        def local_submit(rss, _data):
            nonlocal active_writes, max_active_writes
            url = str(rss["url"])
            existing = persisted_urls.get(url)
            if existing:
                return {"status": True, "subscribed": True, "already_subscribed": True,
                        "local": True, "rss_id": existing["id"]}
            with write_guard:
                active_writes += 1
                max_active_writes = max(max_active_writes, active_writes)
            mod.time.sleep(0.01)
            item = {"id": len(persisted_urls) + 1, "url": url}
            persisted_urls[url] = item
            with write_guard:
                active_writes -= 1
            return {"status": True, "subscribed": True, "local": True, "rss_id": item["id"]}

        bind_subscription_service(monitor)
        monitor.subscription_service.local_submit = local_submit
        results: list[dict[str, object]] = []

        def submit(url: str) -> None:
            results.append(monitor.submit_subscription({"official_title": "Same title"}, {"url": url}))

        threads = [
            threading.Thread(target=submit, args=(f"https://example.invalid/rss/{index}",))
            for index in range(3)
        ]
        for thread in threads:
            thread.start()
        for thread in threads:
            thread.join()

        self.assertEqual(max_active_writes, 1)
        self.assertEqual(len(results), 3)
        self.assertTrue(all(result["subscribed"] for result in results))
        duplicate = monitor.submit_subscription(
            {"official_title": "Same title"},
            {"url": "https://example.invalid/rss/1"},
        )
        self.assertTrue(duplicate["already_subscribed"])
        self.assertEqual(len(persisted_urls), 3)

    def test_qb_submit_prefers_magnet_before_torrent_bytes(self):
        monitor = mod.Monitor.__new__(mod.Monitor)
        info_hash = "a" * 40
        source_url = f"https://mikanani.me/Download/20260708/{info_hash}.torrent"
        magnet = mod.magnet_from_source("Demo - 01", source_url, info_hash)

        class FakeQb:
            def __init__(self):
                self.urls = []

            def add_url(self, url, save_path):
                self.urls.append((url, save_path))

            def add_torrent_bytes(self, *_args, **_kwargs):
                raise AssertionError("torrent bytes should not be submitted when magnet exists")

        class FakeRss:
            def registered_purpose(self, _url):
                return "general"

            def fetch_bytes(self, _url, *, purpose="general"):
                raise AssertionError("torrent URL should not be fetched when magnet exists")

        monitor.qb = FakeQb()
        monitor.rss = FakeRss()

        bind_download_service(monitor)
        result = monitor.add_download_source_to_qb(
            source_url=source_url,
            magnet=magnet,
            title="Demo - 01",
            info_hash=info_hash,
            save_path="/downloads/Demo/Season 1",
        )

        self.assertEqual(result["submit_source_type"], "magnet")
        self.assertEqual(len(monitor.qb.urls), 1)
        self.assertTrue(monitor.qb.urls[0][0].startswith("magnet:?xt=urn:btih:"))

    def test_torrent_url_candidates_add_mikanani_mirror(self):
        url = "https://mikan.tangbai.cc/Download/20260704/" + "a" * 40 + ".torrent"

        candidates = mod.torrent_url_candidates(url)

        self.assertEqual(candidates[0], url)
        self.assertIn("https://mikanani.me/Download/20260704/" + "a" * 40 + ".torrent", candidates)

    def test_fetch_bytes_tries_mikanani_mirror_after_tls_failure(self):
        settings = mod.Settings.from_env()
        settings.bgm_retries = 1
        rss = mod.RssClient(settings, mod.JsonCache(Path(tempfile.mkdtemp()) / "cache.json"))
        calls = []

        class FakeResponse(io.BytesIO):
            def read(self, *_args):
                return b"torrent-bytes"

        class FakeOpener:
            def open(self, req, timeout):
                calls.append(req.full_url)
                if "mikan.tangbai.cc" in req.full_url:
                    raise mod.urllib.error.URLError("tls eof")
                return FakeResponse()

            def open_public(self, req, timeout, pin_target=None):
                # 镜像重试断言与门禁无关, 直通回放(真门见 test_rss_pinned_transport)。
                return self.open(req, timeout)

        rss.opener = FakeOpener()
        url = "https://mikan.tangbai.cc/Download/20260704/" + "a" * 40 + ".torrent"

        self.assertEqual(rss.fetch_bytes(url), b"torrent-bytes")
        self.assertEqual(calls[0], url)
        self.assertEqual(calls[1], url.replace("mikan.tangbai.cc", "mikanani.me"))

    def test_cached_retry_source_reuses_status_source(self):
        monitor = mod.Monitor.__new__(mod.Monitor)
        attach_catalog_snapshot(monitor)
        info_hash = "b" * 40
        source_url = f"https://mikanani.me/Download/20260708/{info_hash}.torrent"
        monitor.latest_status = {
            "items": [
                {
                    "id": 6,
                    "title": "Demo",
                    "episode_statuses": [
                        {
                            "episode": 85,
                            "retry_source_url": source_url,
                            "retry_source_hash": info_hash,
                            "retry_source_type": "rss",
                        }
                    ],
                }
            ]
        }

        bind_download_service(monitor)
        source = monitor.cached_retry_source(6, 85, None, info_hash)

        self.assertIsNotNone(source)
        self.assertEqual(source["url"], source_url)
        self.assertEqual(source["hash"], info_hash)
        self.assertTrue(source["magnet"].startswith("magnet:?xt=urn:btih:"))

    def test_chi_cht_filter_does_not_match_chs(self):
        filters = mod.ab_filter_values(r"\[(?:CHI|CHT)(?:_|\]),BIG5")

        self.assertFalse(any(mod.filter_matches_title("[Group] Demo - 01 [CHS_JPN].mkv", f) for f in filters))
        self.assertTrue(any(mod.filter_matches_title("[Group] Demo - 01 [CHI_JPN].mkv", f) for f in filters))
        self.assertTrue(any(mod.filter_matches_title("[Group] Demo - 01 [CHT_JPN].mkv", f) for f in filters))

    def test_bulk_upload_plan_returns_manual_resolution_instead_of_failing(self):
        monitor = mod.Monitor.__new__(mod.Monitor)
        monitor.settings = mod.Settings.from_env()
        fake_item = {
            "id": 999,
            "title": "Test Show",
            "raw_title": "Test Show",
            "local": {"files": []},
            "episode_statuses": [
                {
                    "episode": 10,
                    "status": "downloading",
                    "qb_tasks": [
                        {
                            "hash": "a" * 40,
                            "name": "Test - 10",
                            "content_path": "/downloads/Test/10.mkv",
                            "size": 1000,
                            "state": "stalledDL",
                        }
                    ],
                },
                {
                    "episode": 11,
                    "status": "downloading",
                    "qb_tasks": [
                        {
                            "hash": "b" * 40,
                            "name": "Test - 11",
                            "content_path": "/downloads/Test/11.mkv",
                            "size": 1000,
                            "state": "stalledDL",
                        }
                    ],
                },
            ],
        }
        monitor.status_item_by_id = types.MethodType(lambda self, bangumi_id: fake_item, monitor)

        class FakeAI:
            def available(self):
                return True

            def chat_json(self, *args, **kwargs):
                return {
                    "matches": [
                        {
                            "file_index": 0,
                            "episode": 12,
                            "confidence": 0.95,
                            "reason": "filename says episode 12, target set has no episode 12",
                        }
                    ],
                    "unrecognized": [],
                }

        monitor.ai_client = types.MethodType(lambda self: FakeAI(), monitor)
        bind_upload_planning(monitor)
        payload = monitor.bulk_upload_plan_payload(
            {
                "bangumi_id": 999,
                "files": [
                    {
                        "index": 0,
                        "name": "Test Show - 12.mkv",
                        "relative_path": "Test Show - 12.mkv",
                        "size": 1000,
                    }
                ],
            }
        )

        self.assertTrue(payload["ok"])
        self.assertEqual(payload["needs_resolution_count"], 1)
        self.assertTrue(payload["entries"][0]["needs_resolution"])
        self.assertEqual(len(payload["entries"][0]["target_options"]), 2)

    def test_bulk_upload_plan_allows_selected_episodes_without_ai(self):
        monitor = mod.Monitor.__new__(mod.Monitor)
        monitor.settings = mod.Settings.from_env()
        fake_item = {
            "id": 999,
            "title": "Test Show",
            "raw_title": "Test Show",
            "local": {"files": []},
            "episode_statuses": [
                {"episode": 1, "status": "complete", "qb_tasks": []},
                {"episode": 2, "status": "missing", "qb_tasks": []},
            ],
        }
        monitor.status_item_by_id = types.MethodType(lambda self, bangumi_id: fake_item, monitor)

        class NoAI:
            def available(self):
                return False

        monitor.ai_client = types.MethodType(lambda self: NoAI(), monitor)
        bind_upload_planning(monitor)
        payload = monitor.bulk_upload_plan_payload(
            {
                "bangumi_id": 999,
                "selected_episodes": [1, 2],
                "files": [
                    {"index": 0, "name": "Test Show - 01.mkv", "relative_path": "Test Show - 01.mkv", "size": 1000},
                    {"index": 1, "name": "Test Show - 02.mkv", "relative_path": "Test Show - 02.mkv", "size": 1000},
                ],
            }
        )

        self.assertTrue(payload["ok"])
        self.assertEqual([entry["episode"] for entry in payload["entries"]], [1, 2])
        self.assertTrue(all(any(option["mode"] == "direct" for option in entry["target_options"]) for entry in payload["entries"]))

    def test_direct_episode_upload_stays_in_bangumi_directory(self):
        with tempfile.TemporaryDirectory() as td:
            root = Path(td)
            monitor = mod.Monitor.__new__(mod.Monitor)
            monitor.settings = mod.Settings.from_env()
            monitor.settings.downloads_host = root
            item = {
                "id": 77,
                "local": {"paths": [str(root / "Demo" / "Season 1")], "files": []},
                "episode_statuses": [{"episode": 2, "status": "missing"}],
            }
            monitor.status_item_by_id = types.MethodType(lambda self, bangumi_id: item, monitor)
            monitor.ab_bangumi_row = types.MethodType(
                lambda self, bangumi_id: {"id": 77, "save_path": "/downloads/Demo/Season 1"},
                monitor,
            )
            bind_upload_execution(monitor)
            monitor.upload_installation.record_manual_upload = lambda *args, **kwargs: None
            monitor.start_background_refresh = types.MethodType(lambda self, force_refresh=False: True, monitor)
            content = b"video-data"

            bind_playback_services(monitor)
            result = monitor.upload_for_episode_file(
                77,
                2,
                "../Demo - 02.mkv",
                len(content),
                io.BytesIO(content),
            )

            target = Path(result["target"])
            self.assertEqual(target.read_bytes(), content)
            self.assertTrue(root.resolve() in target.resolve().parents)
            self.assertFalse(result["seeded"])

    def test_media_upload_transaction_recovers_after_record_failure(self):
        with tempfile.TemporaryDirectory() as td:
            root = Path(td)
            target = root / "Demo" / "Season 1" / "01.mkv"
            target.parent.mkdir(parents=True)
            target.write_bytes(b"old-video")
            temporary = target.with_name(".upload.part")
            temporary.write_bytes(b"new-video")
            monitor = mod.Monitor.__new__(mod.Monitor)
            monitor.settings = mod.Settings.from_env()
            monitor.settings.downloads_host = root
            bind_upload_installation(monitor)
            monitor.upload_installation.record_manual_upload = mock.Mock(side_effect=RuntimeError("cache unavailable"))

            with self.assertRaises(RuntimeError):
                monitor.install_uploaded_media(target, temporary, "01.mkv")

            self.assertEqual(target.read_bytes(), b"new-video")
            self.assertEqual(len(list(target.parent.glob(".*.abupl-backup-*"))), 1)
            journals = list((root / ".ab-upload-journals").glob("*.json"))
            self.assertEqual(len(journals), 1)

            monitor.upload_installation.record_manual_upload = mock.Mock()
            self.assertTrue(monitor.recover_media_upload_journal(journals[0]))
            self.assertEqual(target.read_bytes(), b"new-video")
            self.assertFalse(list(target.parent.glob(".*.abupl-backup-*")))
            self.assertFalse(journals[0].exists())
            monitor.upload_installation.record_manual_upload.assert_called_once()

    def test_media_upload_recovery_preserves_manual_change_and_backup(self):
        with tempfile.TemporaryDirectory() as td:
            root = Path(td)
            target = root / "Demo" / "01.mkv"
            target.parent.mkdir(parents=True)
            target.write_bytes(b"original")
            temporary = target.with_name(".upload.part")
            temporary.write_bytes(b"uploaded")
            monitor = mod.Monitor.__new__(mod.Monitor)
            monitor.settings = mod.Settings.from_env()
            monitor.settings.downloads_host = root
            bind_upload_installation(monitor)
            monitor.upload_installation.record_manual_upload = mock.Mock(side_effect=RuntimeError("cache unavailable"))

            with self.assertRaises(RuntimeError):
                monitor.install_uploaded_media(target, temporary, "01.mkv")
            target.write_bytes(b"manual-replacement")
            journal = next((root / ".ab-upload-journals").glob("*.json"))
            backup = next(target.parent.glob(".*.abupl-backup-*"))
            monitor.upload_installation.record_manual_upload = mock.Mock()

            with self.assertRaisesRegex(RuntimeError, "manual changes"):
                monitor.recover_media_upload_journal(journal)

            self.assertEqual(target.read_bytes(), b"manual-replacement")
            self.assertEqual(backup.read_bytes(), b"original")
            self.assertTrue(journal.exists())
            monitor.upload_installation.record_manual_upload.assert_not_called()

    def test_concurrent_media_uploads_are_serialized_without_partial_file(self):
        with tempfile.TemporaryDirectory() as td:
            root = Path(td)
            target = root / "Demo" / "01.mkv"
            target.parent.mkdir(parents=True)
            target.write_bytes(b"original")
            monitor = mod.Monitor.__new__(mod.Monitor)
            monitor.settings = mod.Settings.from_env()
            monitor.settings.downloads_host = root
            bind_upload_installation(monitor)
            monitor.upload_installation.record_manual_upload = mock.Mock()
            errors = []
            barrier = threading.Barrier(2)

            def install(value):
                temporary = target.with_name(f".{value.decode()}.part")
                temporary.write_bytes(value)
                barrier.wait()
                try:
                    monitor.install_uploaded_media(target, temporary, "01.mkv")
                except Exception as exc:
                    errors.append(exc)

            threads = [
                threading.Thread(target=install, args=(b"upload-a",)),
                threading.Thread(target=install, args=(b"upload-b",)),
            ]
            for thread in threads:
                thread.start()
            for thread in threads:
                thread.join()

            self.assertEqual(errors, [])
            self.assertIn(target.read_bytes(), {b"upload-a", b"upload-b"})
            self.assertFalse(list(target.parent.glob(".*.abupl-backup-*")))
            self.assertFalse(list((root / ".ab-upload-journals").glob("*.json")))

    def test_retry_reuses_healthy_qb_task_without_delete(self):
        torrent_hash = "b" * 40

        class FakeQb:
            def __init__(self):
                self.calls = []

            def torrents(self):
                return [{"hash": torrent_hash, "state": "stalledDL", "save_path": "/downloads/Demo", "content_path": "/downloads/Demo/01.mkv"}]

            def __getattr__(self, name):
                def call(*args):
                    self.calls.append((name, *args))

                return call

        monitor = mod.Monitor.__new__(mod.Monitor)
        monitor.qb = FakeQb()
        bind_download_service(monitor)
        result = monitor.prepare_existing_qb_retry(torrent_hash, "/downloads/Demo")

        self.assertTrue(result["reused"])
        self.assertFalse(result["removed"])
        self.assertNotIn("delete", [call[0] for call in monitor.qb.calls])
        self.assertEqual(
            [call[0] for call in monitor.qb.calls],
            ["resume", "force_start", "reannounce"],
        )

    def test_retry_preserves_stuck_task_without_verified_replacement(self):
        torrent_hash = "c" * 40

        class FakeQb:
            def __init__(self):
                self.present = True
                self.calls = []

            def torrents(self):
                return [{"hash": torrent_hash, "state": "metaDL", "save_path": "/downloads/Demo", "content_path": ""}] if self.present else []

            def delete(self, value, delete_files=False):
                self.calls.append((value, delete_files))
                self.present = False

        monitor = mod.Monitor.__new__(mod.Monitor)
        monitor.qb = FakeQb()
        bind_download_service(monitor)
        with self.assertRaisesRegex(ValueError, "来源"):
            monitor.prepare_existing_qb_retry(torrent_hash, "/downloads/Demo")
        self.assertEqual(monitor.qb.calls, [])
        verified = mock.Mock()
        result = monitor.download_service.prepare_existing_qb_retry(torrent_hash, "/downloads/Demo", before_remove=verified)
        verified.assert_called_once_with()
        self.assertTrue(result["removed"])
        self.assertFalse(result["reused"])
        self.assertEqual(monitor.qb.calls, [(torrent_hash, False)])

    def test_qb_verification_keeps_mismatched_upload_paused(self):
        torrent_hash = "d" * 40

        class FakeQb:
            def __init__(self):
                self.calls = []

            def recheck(self, value):
                self.calls.append(("recheck", value))

            def torrents(self):
                return [{"hash": torrent_hash, "state": "stoppedDL", "progress": 0.75}]

            def pause(self, value):
                self.calls.append(("pause", value))

            def resume(self, value):
                self.calls.append(("resume", value))

            def force_start(self, value, enabled):
                self.calls.append(("force_start", value, enabled))

        monitor = mod.Monitor.__new__(mod.Monitor)
        monitor.qb = FakeQb()
        bind_upload_finalization(monitor)
        with mock.patch.object(mod.time, "sleep", return_value=None):
            warnings = monitor.finish_qb_media_replace([torrent_hash])

        self.assertTrue(any("does not match" in warning for warning in warnings))
        self.assertIn(("pause", torrent_hash), monitor.qb.calls)
        self.assertNotIn(("resume", torrent_hash), monitor.qb.calls)
        self.assertFalse(any(call[0] == "force_start" for call in monitor.qb.calls))

    def test_qb_verification_resumes_only_fully_matching_upload(self):
        torrent_hash = "e" * 40

        class FakeQb:
            def __init__(self):
                self.calls = []

            def recheck(self, value):
                self.calls.append(("recheck", value))

            def torrents(self):
                return [{"hash": torrent_hash, "state": "stoppedUP", "progress": 1.0}]

            def resume(self, value):
                self.calls.append(("resume", value))

            def force_start(self, value, enabled):
                self.calls.append(("force_start", value, enabled))

        monitor = mod.Monitor.__new__(mod.Monitor)
        monitor.qb = FakeQb()
        bind_upload_finalization(monitor)
        with mock.patch.object(mod.time, "sleep", return_value=None):
            warnings = monitor.finish_qb_media_replace([torrent_hash])

        self.assertEqual(warnings, [])
        self.assertIn(("resume", torrent_hash), monitor.qb.calls)
        self.assertIn(("force_start", torrent_hash, True), monitor.qb.calls)

    def test_upload_returns_before_qb_verification_and_exposes_finalize_work(self):
        with tempfile.TemporaryDirectory() as td:
            root = Path(td)
            target = root / "Demo" / "01.mkv"
            torrent_hash = "f" * 40

            class FakeQb:
                def torrents(self):
                    return [{
                        "hash": torrent_hash, "added_on": 100, "upspeed": 0, "dlspeed": 0,
                        "name": "Demo - 01", "save_path": "/downloads/Demo", "state": "stoppedDL",
                        "content_path": str(target),
                        "size": 10,
                    }]

            monitor = mod.Monitor.__new__(mod.Monitor)
            monitor.settings = mod.Settings.from_env()
            monitor.settings.downloads_host = root
            monitor.cache = mod.JsonCache(root / "cache.json")
            monitor.job_lock = threading.RLock()
            monitor._build_background_job_service()
            monitor.qb = FakeQb()
            bind_upload_execution(monitor)
            monitor.upload_finalization.finish_qb_media_replace = mock.Mock(side_effect=AssertionError("must run in worker"))

            result = monitor.upload_for_torrent(
                torrent_hash=torrent_hash,
                filename="01.mkv",
                content_length=10,
                stream=io.BytesIO(b"0123456789"),
            )

            self.assertEqual(target.read_bytes(), b"0123456789")
            self.assertEqual(result["_qb_finalize"]["torrent_hashes"], [torrent_hash])
            monitor.upload_finalization.finish_qb_media_replace.assert_not_called()

    def test_source_upload_repairs_existing_metadl_task_with_torrent_metadata(self):
        with tempfile.TemporaryDirectory() as td:
            root = Path(td)
            from ab_monitor.rules.torrent_metadata import read_torrent_metadata
            torrent_bytes = b"d4:infod6:lengthi10e4:name13:Demo - 01.mkvee"
            torrent_hash, _ = read_torrent_metadata(torrent_bytes)

            class FakeQb:
                def __init__(self):
                    self.added = []

                def torrents(self):
                    return [{
                        "hash": torrent_hash, "added_on": 100, "upspeed": 0, "dlspeed": 0,
                        "state": "stoppedDL",
                        "size": 0,
                        "content_path": "",
                        "save_path": "/downloads/Demo/Season 1",
                    }]

                def add_torrent_bytes(self, data, name, save_path, *, tag=None):
                    self.added.append((data, name, save_path))

            class FakeRss:
                def registered_purpose(self, _url):
                    return "general"

                def fetch_bytes(self, _url, *, purpose="general"):
                    return torrent_bytes

            monitor = mod.Monitor.__new__(mod.Monitor)
            monitor.settings = mod.Settings.from_env()
            monitor.settings.downloads_host = root
            monitor.qb = FakeQb()
            monitor.rss = FakeRss()
            monitor.source_upload_context = mock.Mock(return_value=(
                {
                    "url": f"https://mikanani.me/Download/20220101/{torrent_hash}.torrent",
                    "hash": torrent_hash,
                    "name": "Demo - 01",
                    "source_type": "ab",
                },
                {"save_path": "/downloads/Demo/Season 1"},
            ))
            bind_upload_execution(monitor)
            monitor.upload_planning.source_upload_context = monitor.__dict__["source_upload_context"]
            result = monitor.upload_for_source(
                payload={"bangumi_id": 1, "episode": 1},
                filename="downloaded-name.mkv", content_length=10, stream=io.BytesIO(b"0123456789"))

            self.assertTrue(result["metadata_repaired"])
            self.assertEqual(len(monitor.qb.added), 1)
            self.assertEqual(monitor.qb.added[0][0], b"d4:infod6:lengthi10e4:name13:Demo - 01.mkvee")
            self.assertEqual(
                (root / "Demo" / "Season 1" / "Demo - 01.mkv").read_bytes(),
                b"0123456789",
            )

    def test_active_upload_finalize_job_blocks_duplicate_target(self):
        with tempfile.TemporaryDirectory() as td:
            monitor = mod.Monitor.__new__(mod.Monitor)
            monitor.cache = mod.JsonCache(Path(td) / "cache.json")
            monitor.job_lock = threading.RLock()
            monitor._build_background_job_service()
            monitor._build_upload_conflict_service()
            torrent_hash = "a" * 40
            user = {"id": "u1", "username": "demo"}
            created = monitor.enqueue_upload_finalize_job(
                [torrent_hash],
                user,
                "Demo - 01",
                start_thread=False,
            )

            self.assertFalse(created["job"]["cancelable"])
            with self.assertRaisesRegex(ValueError, "正在安全落盘"):
                monitor.ensure_upload_targets_available([torrent_hash])
            with self.assertRaisesRegex(ValueError, "不可取消"):
                monitor.job_action_payload(
                    {"job_id": created["job"]["id"], "action": "cancel"},
                    user,
                )

    def test_background_subscribe_job_persists_after_completion(self):
        with tempfile.TemporaryDirectory() as td, completed_background_workers():
            monitor = mod.Monitor.__new__(mod.Monitor)
            monitor.cache = mod.JsonCache(Path(td) / "cache.json")
            monitor.job_lock = threading.RLock()
            monitor._build_background_job_service()
            monitor.subscribe_mikan_payload = types.MethodType(
                lambda self, payload: {"ok": True, "message": "done", "waiting": False},
                monitor,
            )
            monitor.start_background_refresh = types.MethodType(lambda self, force_refresh=False: True, monitor)

            monitor._build_notification_services()
            bind_test_job_execution(monitor)
            created = monitor.enqueue_subscribe_job(
                {
                    "mikan_bangumi_id": 123,
                    "auto_select": True,
                    "dry_run": False,
                    "client_action_key": "abc",
                    "display_title": "Test Show",
                },
                {"id": "u1", "username": "demo", "role": "user"},
            )

            self.assertTrue(created["background"])
            job_id = created["job"]["id"]
            for _ in range(50):
                jobs = monitor.cache.get_any("background_jobs", "items") or {}
                if jobs.get(job_id, {}).get("status") == "succeeded":
                    break
                mod.time.sleep(0.02)

            payload = monitor.jobs_payload({"id": "u1", "username": "demo", "role": "user"})
            job = next(item for item in payload["jobs"] if item["id"] == job_id)
            self.assertEqual(job["status"], "succeeded")
            self.assertEqual(job["percent"], 100)
            self.assertEqual(job["result_message"], "done")

    def test_subscribe_existing_mikan_is_an_idempotent_success(self):
        monitor = mod.Monitor.__new__(mod.Monitor)
        monitor.mikan_detail_payload = types.MethodType(
            lambda self, mikan_id, subgroup_id=None, force_refresh=False: {
                "existing_subscriptions": [
                    {
                        "rss_id": 27,
                        "name": "Test Show",
                        "url": f"https://mikanani.me/RSS/Bangumi?bangumiId={mikan_id}&subgroupid=370",
                    }
                ],
                "groups": [],
            },
            monitor,
        )

        bind_subscription_service(monitor)
        result = monitor.subscribe_mikan_payload(
            {
                "mikan_bangumi_id": 3524,
                "auto_select": True,
                "dry_run": False,
            }
        )

        self.assertTrue(result["ok"])
        self.assertTrue(result["already_subscribed"])
        self.assertFalse(result["subscribed"])
        self.assertIn("无需重复添加", result["message"])

    def test_concurrent_subscribe_requests_reuse_the_same_mikan_job(self):
        with tempfile.TemporaryDirectory() as td:
            monitor = mod.Monitor.__new__(mod.Monitor)
            monitor.cache = mod.JsonCache(Path(td) / "cache.json")
            monitor.job_lock = threading.RLock()
            monitor._build_background_job_service()
            monitor.record_user_mikan_follow = types.MethodType(
                lambda self, *args, **kwargs: None,
                monitor,
            )
            user = {"id": "u1", "username": "demo", "role": "user"}
            first = monitor.enqueue_subscribe_job(
                {
                    "mikan_bangumi_id": 3997,
                    "dry_run": False,
                    "client_action_key": "first-click",
                    "display_title": "Test Show Third Season",
                },
                user,
                start_thread=False,
            )
            second = monitor.enqueue_subscribe_job(
                {
                    "mikan_bangumi_id": 3997,
                    "dry_run": False,
                    "client_action_key": "second-click",
                    "display_title": "Test Show Third Season",
                },
                user,
                start_thread=False,
            )

            self.assertTrue(second["existing"])
            self.assertEqual(first["job"]["id"], second["job"]["id"])
            jobs = monitor.cache.get_any("background_jobs", "items") or {}
            self.assertEqual(len(jobs), 1)

    def test_background_subscribe_failure_uses_ai_summary(self):
        with tempfile.TemporaryDirectory() as td, completed_background_workers():
            monitor = mod.Monitor.__new__(mod.Monitor)
            monitor.cache = mod.JsonCache(Path(td) / "cache.json")
            monitor.job_lock = threading.RLock()
            monitor._build_background_job_service()

            def fail_subscribe(self, payload):
                raise ValueError("raw upstream failure")

            monitor.subscribe_mikan_payload = types.MethodType(fail_subscribe, monitor)
            monitor.summarize_background_job_error = types.MethodType(
                lambda self, job, payload, error: {
                    "summary": "AI 摘要：上游服务暂时不可用，请稍后重试。",
                    "ai_used": True,
                    "ai_error": None,
                },
                monitor,
            )

            monitor._build_notification_services()
            bind_test_job_execution(monitor)
            created = monitor.enqueue_subscribe_job(
                {
                    "mikan_bangumi_id": 456,
                    "auto_select": True,
                    "dry_run": False,
                    "client_action_key": "def",
                    "display_title": "Broken Show",
                },
                {"id": "u1", "username": "demo", "role": "user"},
            )
            job_id = created["job"]["id"]
            for _ in range(50):
                jobs = monitor.cache.get_any("background_jobs", "items") or {}
                if jobs.get(job_id, {}).get("status") == "failed":
                    break
                mod.time.sleep(0.02)

            payload = monitor.jobs_payload({"id": "u1", "username": "demo", "role": "user"})
            job = next(item for item in payload["jobs"] if item["id"] == job_id)
            self.assertEqual(job["status"], "failed")
            self.assertTrue(job["ai_error_used"])
            self.assertIn("AI 摘要", job["message"])
            self.assertIn("raw upstream failure", job["error"])

    def test_jobs_payload_is_scoped_to_current_user_even_for_admin(self):
        with tempfile.TemporaryDirectory() as td:
            monitor = mod.Monitor.__new__(mod.Monitor)
            monitor.cache = mod.JsonCache(Path(td) / "cache.json")
            monitor.job_lock = threading.RLock()
            monitor._build_background_job_service()
            monitor.cache.set(
                "background_jobs",
                "items",
                {
                    "mine": {
                        "id": "mine",
                        "type": "subscribe",
                        "status": "succeeded",
                        "percent": 100,
                        "title": "Mine",
                        "owner_id": "u1",
                        "owner_name": "admin",
                        "created_at": mod.now_iso(),
                        "updated_at": mod.now_iso(),
                        "completed_at": mod.now_iso(),
                    },
                    "other": {
                        "id": "other",
                        "type": "subscribe",
                        "status": "succeeded",
                        "percent": 100,
                        "title": "Other",
                        "owner_id": "u2",
                        "owner_name": "user",
                        "created_at": mod.now_iso(),
                        "updated_at": mod.now_iso(),
                        "completed_at": mod.now_iso(),
                    },
                },
            )

            payload = monitor.jobs_payload({"id": "u1", "username": "admin", "role": "admin"})

            self.assertEqual([job["id"] for job in payload["jobs"]], ["mine"])

    def test_job_cancel_and_delete_state_rules(self):
        with tempfile.TemporaryDirectory() as td:
            monitor = mod.Monitor.__new__(mod.Monitor)
            monitor.cache = mod.JsonCache(Path(td) / "cache.json")
            monitor.job_lock = threading.RLock()
            monitor._build_background_job_service()
            now = mod.now_iso()
            monitor.cache.set(
                "background_jobs",
                "items",
                {
                    "done": {
                        "id": "done",
                        "type": "subscribe",
                        "status": "succeeded",
                        "percent": 100,
                        "title": "Done",
                        "owner_id": "u1",
                        "owner_name": "demo",
                        "created_at": now,
                        "updated_at": now,
                        "completed_at": now,
                    },
                    "running": {
                        "id": "running",
                        "type": "subscribe",
                        "status": "running",
                        "percent": 42,
                        "title": "Running",
                        "owner_id": "u1",
                        "owner_name": "demo",
                        "created_at": now,
                        "updated_at": now,
                    },
                },
            )
            user = {"id": "u1", "username": "demo", "role": "user"}

            cancel_done = monitor.job_action_payload({"job_id": "done", "action": "cancel"}, user)
            self.assertTrue(cancel_done["cancel_failed"])

            cancel_running = monitor.job_action_payload({"job_id": "running", "action": "cancel"}, user)
            self.assertTrue(cancel_running["cancel_requested"])
            self.assertEqual(cancel_running["job"]["status"], "canceling")

            deleted = monitor.job_action_payload({"job_id": "done", "action": "delete"}, user)
            self.assertTrue(deleted["deleted"])
            self.assertNotIn("done", (monitor.cache.get_any("background_jobs", "items") or {}))

    def test_user_follow_is_scoped_and_matches_mikan_subscribe_source(self):
        with tempfile.TemporaryDirectory() as td:
            monitor = mod.Monitor.__new__(mod.Monitor)
            attach_catalog_snapshot(monitor)
            monitor.cache = mod.JsonCache(Path(td) / "cache.json")
            monitor.status_lock = threading.Lock()
            monitor.settings = mod.Settings.from_env()
            monitor.latest_status_ts = mod.time.time()
            monitor.latest_status = {
                "ok": True,
                "items": [
                    {
                        "id": 10,
                        "title": "Smoke Show",
                        "raw_title": "Smoke Show",
                        "rss_link": "https://mikanani.me/RSS/Bangumi?bangumiId=3970&subgroupid=1243",
                    },
                    {
                        "id": 11,
                        "title": "Other Show",
                        "raw_title": "Other Show",
                        "rss_link": "https://mikanani.me/RSS/Bangumi?bangumiId=4000&subgroupid=370",
                    },
                ],
            }

            monitor._build_notification_services()
            monitor.record_user_mikan_follow({"id": "u1", "username": "demo"}, 3970, "Smoke Show")
            mine = monitor.annotate_user_follows(copy.deepcopy(monitor.latest_status), {"id": "u1", "username": "demo"})
            other = monitor.annotate_user_follows(copy.deepcopy(monitor.latest_status), {"id": "u2", "username": "other"})

            self.assertTrue(mine["items"][0]["user_followed"])
            self.assertEqual(mine["items"][0]["user_follow_source"], "subscribe")
            self.assertFalse(mine["items"][1]["user_followed"])
            self.assertFalse(other["items"][0]["user_followed"])

    def test_user_follow_payload_toggles_only_current_item_keys(self):
        with tempfile.TemporaryDirectory() as td:
            monitor = mod.Monitor.__new__(mod.Monitor)
            attach_catalog_snapshot(monitor)
            monitor.cache = mod.JsonCache(Path(td) / "cache.json")
            monitor.status_lock = threading.Lock()
            monitor.settings = mod.Settings.from_env()
            monitor.latest_status_ts = mod.time.time()
            monitor.latest_status = {
                "ok": True,
                "items": [
                    {
                        "id": 20,
                        "title": "Manual Show",
                        "raw_title": "Manual Show",
                        "rss_link": "https://mikanani.me/RSS/Bangumi?bangumiId=5000&subgroupid=370",
                    }
                ],
            }
            user = {"id": "u1", "username": "demo"}

            monitor._build_notification_services()
            followed = monitor.user_follow_payload({"bangumi_id": 20, "follow": True}, user)
            self.assertTrue(followed["followed"])
            store = monitor.cache.get_any("user_follows", "u1")
            self.assertIn("ab:20", store["items"])
            self.assertNotIn("mikan:5000", store["items"])

            unfollowed = monitor.user_follow_payload({"bangumi_id": 20, "follow": False}, user)
            self.assertFalse(unfollowed["followed"])
            store = monitor.cache.get_any("user_follows", "u1")
            self.assertNotIn("ab:20", store["items"])

    def test_series_installments_merge_seasons_but_keep_special_editions_separate(self):
        items = [
            {"id": 1, "title": "Demo 第一季", "season": 1, "host_save_path": "/media/Demo/Season 1", "summary": {"landed_count": 12, "expected_count": 12}},
            {"id": 2, "title": "Demo 第二季", "season": 2, "host_save_path": "/media/Demo/Season 2", "summary": {"landed_count": 3, "expected_count": 12}},
            {"id": 3, "title": "Demo 剧场版", "season": 1, "host_save_path": "/media/Demo/Movie", "summary": {"landed_count": 1, "expected_count": 1}},
        ]
        mod.annotate_series_installments(items)
        self.assertEqual(items[0]["series_key"], items[1]["series_key"])
        self.assertEqual([row["label"] for row in items[0]["series_entries"]], ["第 1 季", "第 2 季", "剧场版"])
        self.assertEqual(items[2]["installment_kind"], "movie")
        self.assertEqual(items[0]["series_key"], items[2]["series_key"])

    def test_special_episode_parser_is_context_specific(self):
        self.assertEqual(mod.extract_special_episode_number("Demo SP01 1080p"), 1)
        self.assertEqual(mod.extract_special_episode_number("Demo OVA04 [CHS]"), 4)
        self.assertEqual(mod.extract_special_episode_number("Demo S00E02.mkv"), 2)
        self.assertIsNone(mod.extract_special_episode_number("Demo - 04 [1080p]"))

    def test_special_sources_do_not_pollute_tv_queue_or_language_filters(self):
        items = [
            {"episode": 1, "episode_kind": "tv", "name": "Demo - 01 [1080P][CHS]", "url": "https://example.test/tv"},
            {"episode": 1, "episode_kind": "sp", "name": "Demo SP01 [1080P][CHT]", "url": "https://example.test/sp"},
        ]
        selected, debug = mod.initial_episode_sources(items, "1080p or higher; Chinese subtitles")
        self.assertEqual([row["url"] for row in selected], ["https://example.test/tv"])
        self.assertEqual(debug["ignored_examples"][0]["reason"], "special episode is not part of the TV from-head queue")
        self.assertEqual(mod.auto_variant_filters_for_selected_sources(items, selected), [])

    def test_initial_cross_group_plan_keeps_sp_separate_from_tv_episode(self):
        monitor = mod.Monitor.__new__(mod.Monitor)
        from backend.ab_monitor.subscriptions.selection import SubscriptionSelectionService
        monitor.subscription_selection = SubscriptionSelectionService(
            requirements=lambda: {}, prompt=lambda: None, filters=lambda: [],
            rss_rows=lambda: [], bangumi_rows=lambda: [], feed=lambda *a, **k: [], model=lambda: None)
        group = {"id": 10, "name": "Group", "rss_url": "https://example.test/rss"}
        candidate = {
            "group_id": 10,
            "group_name": "Group",
            "group": group,
            "score": 100,
            "items": [
                {"episode": 1, "episode_kind": "tv", "name": "Demo - 01 [1080P][CHS]", "url": "https://example.test/tv"},
                {"episode": 1, "episode_kind": "sp", "name": "Demo SP01 [1080P][CHS]", "url": "https://example.test/sp"},
            ],
        }
        selected, debug = monitor.initial_sources_across_candidates(
            [candidate], "1080p or higher; Chinese subtitles", [], preferred_group_id=10
        )
        self.assertEqual([(row["episode_kind"], row["episode"]) for row in selected], [("tv", 1), ("sp", 1)])
        self.assertEqual(debug["selected_special_episodes"], [1])

        monitor.qb = type("Qb", (), {"torrents": lambda _self: []})()
        bind_download_service(monitor)
        result = monitor.ensure_initial_downloads(selected, "/downloads/Demo/Season 1", dry_run=True)
        self.assertEqual(result["submitted_count"], 2)

    def test_tv_status_excludes_explicit_s00_source(self):
        statuses, _numbering = mod.build_episode_statuses(
            2,
            [{"sort": 1}, {"sort": 2}],
            {"files": []},
            [],
            [],
            [{"episode": 2, "episode_kind": "sp", "name": "Demo S00E02", "url": "https://example.test/sp"}],
            [],
        )
        episode_two = next(row for row in statuses if row["episode"] == 2)
        self.assertEqual(episode_two["torrent_links"], [])

    def test_legacy_index_html_frontend_source_stays_removed(self):
        # 2026-12-03 稳定性审查: 本方法前身
        # (test_player_subtitles_scale_with_theater_and_fullscreen_controls_idle)
        # 断言的五条字幕缩放/影院模式字符串只存在于 legacy INDEX_HTML 死串
        # (2412-12762 行, 全仓零消费) 中; React 前端的字幕样式由 frontend
        # vitest 套件守护(192 文件 1779 例)。死串删除后该测试改为守卫删除态:
        # INDEX_HTML 不得复活(与 unique_subtitle_target 删除守卫同形)。
        source = Path(mod.__file__).read_text(encoding="utf-8")
        self.assertNotIn("INDEX_HTML", source,
                         "INDEX_HTML 死串(10,351 行)已于 2026-12-03 审查删除, 不得复活")
        self.assertNotIn('<!doctype html>', source,
                         "legacy 内嵌前端 HTML 已由 frontend/ React 应用取代, 不得回归")


class _FakeHTTPResponse:
    def __init__(self, payload):
        self.payload = payload

    def __enter__(self):
        return self

    def __exit__(self, *exc_info):
        return False

    def read(self, size=-1):
        return io.BytesIO(json.dumps(self.payload).encode("utf-8")).read(size)


class _FakeHTTPErrorOpener:
    def __init__(self, code, raw):
        self.code = code
        self.raw = raw

    def open(self, req, timeout=45):
        raise urllib.error.HTTPError(
            req.full_url, self.code, "error", {}, io.BytesIO(self.raw.encode("utf-8"))
        )


class _DowngradingAIOpener:
    """Fails with a canned 400 mentioning temperature until the body drops it."""

    def __init__(self):
        self.requests = []

    def open(self, req, timeout=45):
        body = json.loads(req.data.decode("utf-8"))
        self.requests.append(body)
        if "temperature" in body:
            raw = '{"error":"parameter temperature is invalid, trace https://10.0.0.5/internal"}'
            raise urllib.error.HTTPError(
                req.full_url, 400, "error", {}, io.BytesIO(raw.encode("utf-8"))
            )
        return _FakeHTTPResponse({"choices": [{"message": {"content": "pong"}}]})


class OpenAICompatErrorSanitizationTests(unittest.TestCase):
    def _client(self):
        return mod.OpenAICompatClient(
            {
                "ai": {
                    "enabled": True,
                    "base_url": "https://api.example.test/v1",
                    "model": "model",
                    "api_key": "secret",
                }
            }
        )

    def test_openai_compat_error_keeps_downgrade_marker(self):
        client = self._client()
        client.opener = _FakeHTTPErrorOpener(
            400,
            '{"error":"temperature is not supported, see https://internal.proxy.local/docs account=acct-1"}',
        )
        with self.assertRaises(ValueError) as ctx:
            client._request_chat({"temperature": 0})
        message = str(ctx.exception)
        self.assertIn("AI HTTP 400", message)
        self.assertIn("unsupported_parameter=temperature", message)
        self.assertNotIn("internal.proxy.local", message)
        self.assertNotIn("acct-1", message)
        self.assertNotIn("is not supported", message)

        client.opener = _FakeHTTPErrorOpener(
            400, '{"error":"insufficient balance, contact https://billing.internal"}'
        )
        with self.assertRaises(ValueError) as ctx:
            client._request_chat({"temperature": 0})
        message = str(ctx.exception)
        self.assertIn("AI HTTP 400", message)
        self.assertNotIn("billing.internal", message)
        self.assertNotIn("insufficient balance", message)
        self.assertNotIn("unsupported_parameter", message)

    def test_openai_compat_downgrade_still_works_after_sanitization(self):
        client = self._client()
        opener = _DowngradingAIOpener()
        client.opener = opener
        payload, accepted = client._request_chat_compatible({"model": "model", "temperature": 0})
        self.assertEqual(payload["choices"][0]["message"]["content"], "pong")
        self.assertNotIn("temperature", accepted)
        self.assertEqual(len(opener.requests), 2)


# Keep the legacy unittest entry point collecting the extracted contract.
from legacy_video_quota_cases import ServeVideoQuotaTests  # noqa: E402, F401

if __name__ == "__main__":
    unittest.main()

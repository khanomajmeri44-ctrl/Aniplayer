from __future__ import annotations

import asyncio
import email.utils
import gc
import hashlib
import json
import threading
import time
from datetime import UTC, datetime
from pathlib import Path
from types import SimpleNamespace
from typing import Any

import httpx
import pytest
from ab_monitor.config import AppConfig
from ab_monitor.integrations.dandanplay import DandanplayClient, DandanplayConfig, DandanplayError
from ab_monitor.main import create_app
from ab_monitor.repositories.state import StateRepository
from ab_monitor.services.danmaku import (
    HARD_TTL_SECONDS,
    SOFT_TTL_SECONDS,
    DanmakuService,
    file_head_md5,
    parse_comment,
)
from fastapi.testclient import TestClient
from runtime_test_support import graph_for

ROOT = Path(__file__).resolve().parents[1]


def danmaku_ports(monitor: Any) -> Any:
    from ab_monitor.capabilities.playback import DanmakuCapabilities

    return DanmakuCapabilities(monitor.app_settings, monitor.video_payload,
                                lambda: monitor.settings.downloads_host,
                                monitor.status_item_by_id, monitor.video_duration_seconds)


def test_signature_uses_path_but_not_query() -> None:
    expected = DandanplayClient.signature("app", 123, "/api/v2/comment/1", "secret")
    raw = hashlib.sha256(b"app123/api/v2/comment/1secret").digest()
    import base64

    assert expected == base64.b64encode(raw).decode("ascii")


@pytest.mark.parametrize(
    ("raw", "expected"),
    [
        ({"cid": 1, "p": "12.5,1,16777215,user", "m": "hello"}, {"mode": "rtl", "color": "#ffffff", "time": 12.5}),
        ({"cid": 2, "p": "4,4,255,user", "m": "bottom"}, {"mode": "bottom", "color": "#0000ff", "time": 4.0}),
        ({"cid": 3, "p": "5,5,16711680,user", "m": "top"}, {"mode": "top", "color": "#ff0000", "time": 5.0}),
    ],
)
def test_comment_modes_and_colors(raw: dict[str, Any], expected: dict[str, Any]) -> None:
    parsed = parse_comment(raw)
    assert parsed is not None
    for key, value in expected.items():
        assert parsed[key] == value


@pytest.mark.parametrize(
    "raw",
    [
        {},
        {"cid": 1, "p": "bad,1,1", "m": "x"},
        {"cid": 1, "p": "1,9,1", "m": "x"},
        {"cid": 1, "p": "-1,1,1", "m": "x"},
        {"cid": 1, "p": "1,1,1", "m": "\x00\x01"},
    ],
)
def test_invalid_comments_are_rejected(raw: dict[str, Any]) -> None:
    assert parse_comment(raw) is None


def test_comments_without_ids_get_stable_distinct_synthetic_ids() -> None:
    first = parse_comment({"p": "1,1,16777215,user", "m": "first"})
    repeated = parse_comment({"p": "1,1,16777215,user", "m": "first"})
    second = parse_comment({"p": "1,1,16777215,user", "m": "second"})
    assert first is not None and repeated is not None and second is not None
    assert first["cid"] < 0
    assert first["cid"] == repeated["cid"]
    assert first["cid"] != second["cid"]


def test_client_retries_transient_failure_and_accepts_safe_307_redirect() -> None:
    calls = {"comments": 0, "cdn": 0}

    def handler(request: httpx.Request) -> httpx.Response:
        if request.url.host == "cas2.dandanplay.net":
            calls["cdn"] += 1
            return httpx.Response(200, json={"comments": []})
        calls["comments"] += 1
        if calls["comments"] == 1:
            return httpx.Response(503)
        return httpx.Response(307, headers={"Location": "https://cas2.dandanplay.net/comments/1"})

    async def run() -> dict[str, Any]:
        config = DandanplayConfig(True, "app", ("secret",), "", "1.0")
        async with httpx.AsyncClient(transport=httpx.MockTransport(handler), follow_redirects=False) as client:
            return await DandanplayClient(client, config).comments(1)

    assert asyncio.run(run()) == {"comments": []}
    assert calls == {"comments": 2, "cdn": 1}


def test_client_recovers_from_host_clock_skew(monkeypatch: pytest.MonkeyPatch) -> None:
    calls = 0
    server_time = time.time() - 8 * 60 * 60
    server_date = email.utils.format_datetime(datetime.fromtimestamp(server_time, UTC), usegmt=True)
    monkeypatch.setattr(DandanplayClient, "_clock_offset_seconds", 0.0)

    def handler(request: httpx.Request) -> httpx.Response:
        nonlocal calls
        calls += 1
        timestamp = int(request.headers["X-Timestamp"])
        if calls == 1:
            assert abs(timestamp - time.time()) < 3
            return httpx.Response(
                403,
                headers={"X-Error-Message": "Invalid Timestamp", "Date": server_date},
            )
        assert abs(timestamp - server_time) < 3
        return httpx.Response(200, json={"success": True, "animes": []})

    async def run() -> dict[str, Any]:
        config = DandanplayConfig(True, "app", ("secret",), "", "1.0")
        async with httpx.AsyncClient(transport=httpx.MockTransport(handler), follow_redirects=False) as client:
            return await DandanplayClient(client, config).search_episodes("anime", "1")

    assert asyncio.run(run()) == {"success": True, "animes": []}
    assert calls == 2


def test_file_hash_reads_only_first_16_mib(tmp_path: Path) -> None:
    path = tmp_path / "video.mkv"
    path.write_bytes(b"a" * (16 * 1024 * 1024) + b"tail-one")
    first = file_head_md5(path)
    path.write_bytes(b"a" * (16 * 1024 * 1024) + b"tail-two")
    assert file_head_md5(path) == first


class FakeSettings:
    def __init__(self, value: dict[str, Any]):
        self.value = value

    def private_payload(self) -> dict[str, Any]:
        return {"danmaku": self.value}


class FakeMonitor:
    def __init__(self, root: Path, video: Path):
        self.settings = SimpleNamespace(downloads_host=root)
        self.app_settings = FakeSettings(
            {"enabled": True, "app_id": "test-app", "app_secret_1": "bad", "app_secret_2": "good", "version": "1.0"}
        )
        self.video = video

    def video_payload(self, _bangumi_id: int, _episode: float, _file: int) -> dict[str, Any]:
        return {"file": {"path": self.video, "name": self.video.name}}

    def video_duration_seconds(self, _path: Path) -> float:
        return 1440.0

    def status_item_by_id(self, _bangumi_id: int) -> dict[str, Any]:
        return {"title": "Test Anime", "raw_title": "Test Anime"}


@pytest.mark.parametrize(("search_finds_episode", "search_status"), [(True, 200), (False, 200), (False, 400)])
def test_unrelated_filename_candidates_do_not_block_catalog_search(
    tmp_path: Path, search_finds_episode: bool, search_status: int,
) -> None:
    video = tmp_path / "4.mkv"
    video.write_bytes(b"video")
    repository = StateRepository(tmp_path / "state.db")
    repository.initialize()
    monitor = FakeMonitor(tmp_path, video)
    monitor.app_settings.value["app_secret_1"] = "good"
    monitor.app_settings.value["app_secret_2"] = ""

    def handler(request: httpx.Request) -> httpx.Response:
        if request.url.path == "/api/v2/match":
            return httpx.Response(200, json={"success": True, "isMatched": False, "matches": [
                {"episodeId": index, "animeTitle": f"Unrelated Show {index}",
                 "episodeTitle": "Episode 4", "shift": 0} for index in range(1, 21)
            ]})
        if request.url.path == "/api/v2/search/episodes":
            assert request.url.params["anime"] == "Test Anime"
            assert request.url.params["episode"] == "4"
            if search_status != 200:
                return httpx.Response(search_status, json={"success": False, "errorMessage": "unavailable"})
            return httpx.Response(200, json={"success": True, "animes": [{
                "animeTitle": "Test Anime", "episodes": [{"episodeId": 1234, "episodeTitle": "Episode 4"}],
            }] if search_finds_episode else []})
        if request.url.path == "/api/v2/comment/1234":
            return httpx.Response(200, json={"count": 1, "comments": [
                {"cid": 41, "p": "0.5,1,16777215,u", "m": "correct episode"},
            ]})
        raise AssertionError(str(request.url))

    async def run() -> dict[str, Any]:
        async with httpx.AsyncClient(transport=httpx.MockTransport(handler)) as client:
            service = DanmakuService(repository, danmaku_ports(monitor), client)
            try:
                result = await service.get("user", 1, 4, 0)
                if search_finds_episode:
                    # The selected result remains a real manual-choice candidate,
                    # even when the filename response already contained 20 rows.
                    chosen = await service.choose_match("user", 1, 4, 0, 1234)
                    assert chosen["episode_id"] == 1234
                return result
            finally:
                await service.close()

    result = asyncio.run(run())
    if search_finds_episode:
        assert result["state"] == "ready"
        assert result["episode_id"] == 1234
        assert result["comments"][0]["text"] == "correct episode"
    else:
        assert result["state"] == "needs_selection"
        assert len(result["candidates"]) == 20
        assert result["comments"] == []


def test_related_ambiguous_matches_keep_manual_choice_without_extra_search(tmp_path: Path) -> None:
    video = tmp_path / "Test Anime 4.mkv"
    video.write_bytes(b"video")
    repository = StateRepository(tmp_path / "state.db")
    repository.initialize()
    monitor = FakeMonitor(tmp_path, video)
    monitor.app_settings.value["app_secret_1"] = "good"
    monitor.app_settings.value["app_secret_2"] = ""

    def handler(request: httpx.Request) -> httpx.Response:
        assert request.url.path == "/api/v2/match", "Related ambiguous results must not search again"
        return httpx.Response(200, json={"success": True, "isMatched": False, "matches": [
            {"episodeId": 10, "animeTitle": "Test Anime", "episodeTitle": "Episode 4", "shift": 0},
            {"episodeId": 11, "animeTitle": "Test Anime", "episodeTitle": "Episode 4", "shift": 1},
        ]})

    async def run() -> dict[str, Any]:
        async with httpx.AsyncClient(transport=httpx.MockTransport(handler)) as client:
            service = DanmakuService(repository, danmaku_ports(monitor), client)
            try:
                return await service.get("user", 1, 4, 0)
            finally:
                await service.close()

    result = asyncio.run(run())
    assert result["state"] == "needs_selection"
    assert [item["episode_id"] for item in result["candidates"]] == [10, 11]


@pytest.mark.parametrize("provider_reports_unique", [False, True])
def test_hardsub_without_original_looks_up_episode_despite_related_weak_matches(
    tmp_path: Path, provider_reports_unique: bool,
) -> None:
    video = tmp_path / "[aniplayer硬翻][VCB-Studio] Sora no Otoshimono [09].mkv"
    video.write_bytes(b"translated video")
    repository = StateRepository(tmp_path / "state.db")
    repository.initialize()
    monitor = FakeMonitor(tmp_path, video)
    monitor.app_settings.value.update(app_secret_1="good", app_secret_2="")
    monitor.status_item_by_id = lambda _id: {"title": "天降之物", "raw_title": "Sora no Otoshimono",
                                            "bangumi_tv": {"subject": {"name": "そらのおとしもの"}}}
    queries = []

    def handler(request: httpx.Request) -> httpx.Response:
        if request.url.path == "/api/v2/match":
            assert json.loads(request.content)["fileName"] == "[VCB-Studio] Sora no Otoshimono [09]"
            weak = [
                {"episodeId": 12, "animeTitle": "天降之物 发条装置之哀女神", "episodeTitle": "剧场版"},
                {"episodeId": 13, "animeTitle": "天降之物 桃源乡计划", "episodeTitle": "第1话 OVA"},
                {"episodeId": 14, "animeTitle": "旋转少女", "episodeTitle": "第9话 夜之盗贼团"},
                {"episodeId": 15, "animeTitle": "天降之物", "episodeTitle": "第7话 9月的故事"},
            ]
            return httpx.Response(200, json={"isMatched": provider_reports_unique,
                                            "matches": [weak[1]] if provider_reports_unique else weak})
        if request.url.path == "/api/v2/search/episodes":
            queries.append(request.url.params["anime"])
            assert request.url.params["episode"] == "9"
            found = request.url.params["anime"] == "そらのおとしもの"
            return httpx.Response(200, json={"animes": [{
                "animeTitle": "そらのおとしもの",
                "episodes": [{"episodeId": 909, "episodeTitle": "第９話"}],
            }] if found else []})
        assert request.url.path == "/api/v2/comment/909"
        return httpx.Response(200, json={"comments": [{"cid": 4, "p": "8,1,255,u", "m": "correct episode"}]})

    async def run():
        async with httpx.AsyncClient(transport=httpx.MockTransport(handler)) as client:
            service = DanmakuService(repository, danmaku_ports(monitor), client)
            try:
                return await service.get("viewer", 1000000289, 9, 0)
            finally:
                await service.close()

    result = asyncio.run(run())
    assert result["episode_id"] == 909
    assert result["comments"][0]["text"] == "correct episode"
    assert queries == ["天降之物", "そらのおとしもの"]


def test_ambiguous_correct_episodes_sort_ahead_of_the_twenty_item_limit(tmp_path: Path) -> None:
    video = tmp_path / "Test Anime 9.mkv"
    video.write_bytes(b"video")
    repository = StateRepository(tmp_path / "state.db")
    repository.initialize()
    monitor = FakeMonitor(tmp_path, video)
    monitor.app_settings.value.update(app_secret_1="good", app_secret_2="")

    def handler(request: httpx.Request) -> httpx.Response:
        assert request.url.path == "/api/v2/match"
        wrong = [{"episodeId": index, "animeTitle": f"Unrelated Show {index}", "episodeTitle": "第9话"}
                 for index in range(1, 21)]
        correct = [{"episodeId": index, "animeTitle": "Test Anime", "episodeTitle": "第9話"}
                   for index in (91, 92)]
        return httpx.Response(200, json={"isMatched": False, "matches": wrong + correct})

    async def run():
        async with httpx.AsyncClient(transport=httpx.MockTransport(handler)) as client:
            service = DanmakuService(repository, danmaku_ports(monitor), client)
            try:
                return await service.get("viewer", 1, 9, 0)
            finally:
                await service.close()

    result = asyncio.run(run())
    assert result["state"] == "needs_selection"
    assert [row["episode_id"] for row in result["candidates"][:2]] == [91, 92]
    assert len(result["candidates"]) == 20


def test_title_search_enriches_duplicate_id_without_losing_provider_shift(tmp_path: Path) -> None:
    video = tmp_path / "4.mkv"
    video.write_bytes(b"video")
    repository = StateRepository(tmp_path / "state.db")
    repository.initialize()
    monitor = FakeMonitor(tmp_path, video)
    monitor.app_settings.value.update(app_secret_1="good", app_secret_2="")

    def handler(request: httpx.Request) -> httpx.Response:
        if request.url.path == "/api/v2/match":
            return httpx.Response(200, json={"success": True, "isMatched": False, "matches": [
                {"episodeId": 1234, "animeTitle": "", "episodeTitle": "Episode 4", "shift": 1.5},
            ]})
        if request.url.path == "/api/v2/search/episodes":
            return httpx.Response(200, json={"success": True, "animes": [{
                "animeTitle": "Test Anime", "episodes": [{"episodeId": 1234, "episodeTitle": "Episode 4"}],
            }]})
        if request.url.path == "/api/v2/comment/1234":
            return httpx.Response(200, json={"count": 1, "comments": [
                {"cid": 41, "p": "0.5,1,16777215,u", "m": "correct episode"},
            ]})
        raise AssertionError(str(request.url))

    async def run() -> dict[str, Any]:
        async with httpx.AsyncClient(transport=httpx.MockTransport(handler)) as client:
            service = DanmakuService(repository, danmaku_ports(monitor), client)
            try:
                return await service.get("user", 1, 4, 0)
            finally:
                await service.close()

    result = asyncio.run(run())
    assert result["state"] == "ready"
    assert result["match"]["anime_title"] == "Test Anime"
    assert result["match"]["shift"] == 1.5
    assert result["comments"][0]["time"] == 2.0


def test_title_search_refresh_preserves_saved_last_filename_choice(tmp_path: Path) -> None:
    from ab_monitor.services.danmaku import video_fingerprint

    video = tmp_path / "4.mkv"
    video.write_bytes(b"video")
    repository = StateRepository(tmp_path / "state.db")
    repository.initialize()
    monitor = FakeMonitor(tmp_path, video)
    monitor.app_settings.value.update(app_secret_1="good", app_secret_2="")
    fingerprint = video_fingerprint(video)
    filename_rows = [
        {"episode_id": index, "anime_title": f"Unrelated Show {index}",
         "episode_title": "Episode 4", "shift": 1.5} for index in range(1, 21)
    ]
    repository.set_cache("dandan_match", fingerprint, {
        "state": "needs_selection", "selected": None, "candidates": filename_rows,
    }, expires_at=time.time() + 3600)

    def handler(request: httpx.Request) -> httpx.Response:
        if request.url.path == "/api/v2/match":
            return httpx.Response(200, json={"success": True, "isMatched": False, "matches": [
                {"episodeId": row["episode_id"], "animeTitle": row["anime_title"],
                 "episodeTitle": row["episode_title"], "shift": row["shift"]} for row in filename_rows
            ]})
        if request.url.path == "/api/v2/search/episodes":
            return httpx.Response(200, json={"success": True, "animes": [{
                "animeTitle": "Test Anime", "episodes": [{"episodeId": 1234, "episodeTitle": "Episode 4"}],
            }]})
        if request.url.path in {"/api/v2/comment/20", "/api/v2/comment/1234"}:
            return httpx.Response(200, json={"count": 1, "comments": [
                {"cid": 41, "p": "0.5,1,16777215,u", "m": request.url.path},
            ]})
        raise AssertionError(str(request.url))

    async def run() -> tuple[dict[str, Any], dict[str, Any]]:
        async with httpx.AsyncClient(transport=httpx.MockTransport(handler)) as client:
            service = DanmakuService(repository, danmaku_ports(monitor), client)
            try:
                chosen = await service.choose_match("user", 1, 4, 0, 20)
                refreshed = await service.get("user", 1, 4, 0, force=True)
                other = await service.get("other", 1, 4, 0)
                assert chosen["episode_id"] == 20
                assert other["episode_id"] == 1234
                return refreshed, await service.choose_match("user", 1, 4, 0, 20)
            finally:
                await service.close()

    refreshed, chosen_again = asyncio.run(run())
    assert refreshed["episode_id"] == 20
    assert chosen_again["episode_id"] == 20
    assert refreshed["match"]["shift"] == 1.5
    assert repository.get_preferences("user")["danmaku_matches"][fingerprint] == 20
    entry = repository.get_cache_entry("dandan_match", fingerprint)
    assert entry is not None
    assert len(entry["value"]["candidates"]) <= 20


def test_double_secret_cache_and_concurrent_single_flight(tmp_path: Path) -> None:
    video = tmp_path / "Test Anime S01E02.mkv"
    video.write_bytes(b"video" * 128)
    calls = {"match": 0, "comments": 0, "auth_failures": 0}

    def handler(request: httpx.Request) -> httpx.Response:
        if request.url.host == "cas2.dandanplay.net":
            calls["comments"] += 1
            return httpx.Response(200, json={"count": 2, "comments": [
                {"cid": 1, "p": "3,1,16777215,u", "m": "one"},
                {"cid": 2, "p": "4,5,255,u", "m": "two"},
            ]})
        if request.headers.get("X-Signature") == DandanplayClient.signature(
            "test-app", int(request.headers["X-Timestamp"]), request.url.path, "bad"
        ):
            calls["auth_failures"] += 1
            return httpx.Response(403, headers={"X-Error-Message": "Invalid Signature"})
        if request.url.path == "/api/v2/match":
            calls["match"] += 1
            return httpx.Response(200, json={"success": True, "isMatched": True, "matches": [
                {"episodeId": 1234, "animeTitle": "Test Anime", "episodeTitle": "Episode 2", "shift": 0},
            ]})
        if request.url.path == "/api/v2/comment/1234":
            return httpx.Response(302, headers={"Location": "https://cas2.dandanplay.net/api/comment/1234"})
        raise AssertionError(str(request.url))

    repository = StateRepository(tmp_path / "state.db")
    repository.initialize()
    monitor = FakeMonitor(tmp_path, video)
    async def run() -> list[dict[str, Any]]:
        async with httpx.AsyncClient(transport=httpx.MockTransport(handler), follow_redirects=False) as client:
            service = DanmakuService(repository, danmaku_ports(monitor), client)
            values = await asyncio.gather(*(service.get(f"user-{index}", 1, 2, 0) for index in range(20)))
            await service.close()
            return values

    results = asyncio.run(run())

    assert all(result["state"] == "ready" and result["count"] == 2 for result in results)
    assert calls == {"match": 1, "comments": 1, "auth_failures": 2}
    cache = repository.get_cache_entry("dandan_comments", "1234")
    assert cache is not None
    assert HARD_TTL_SECONDS - 5 <= float(cache["expires_at"]) - time.time() <= HARD_TTL_SECONDS + 5


def test_expired_danmaku_cache_cleanup(tmp_path: Path) -> None:
    repository = StateRepository(tmp_path / "state.db")
    repository.initialize()
    repository.set_cache("dandan_comments", "old", {"comments": []}, expires_at=10, ts=1)
    repository.set_cache("dandan_comments", "fresh", {"comments": []}, expires_at=100, ts=1)
    assert repository.delete_expired_cache("dandan_comments", now=50) == 1
    assert repository.get_cache_entry("dandan_comments", "old") is None
    assert repository.get_cache_entry("dandan_comments", "fresh") is not None


def test_idle_danmaku_locks_are_weakly_released(tmp_path: Path) -> None:
    repository = StateRepository(tmp_path / "state.db")
    repository.initialize()
    video = tmp_path / "video.mkv"
    video.write_bytes(b"video")

    async def run() -> None:
        async with httpx.AsyncClient(transport=httpx.MockTransport(lambda _request: httpx.Response(500))) as client:
            service = DanmakuService(repository, danmaku_ports(FakeMonitor(tmp_path, video)), client)
            first = await service._lock("same")
            assert await service._lock("same") is first
            for index in range(800):
                await service._lock(f"idle-{index}")
            gc.collect()
            assert len(service._locks) <= 2

    asyncio.run(run())


def test_comment_refresh_releases_cross_process_lease_after_failure(tmp_path: Path) -> None:
    video = tmp_path / "video.mkv"
    video.write_bytes(b"video")
    repository = StateRepository(tmp_path / "state.db")
    repository.initialize()
    monitor = FakeMonitor(tmp_path, video)

    def handler(_request: httpx.Request) -> httpx.Response:
        return httpx.Response(503, json={"success": False, "errorMessage": "temporarily unavailable"})

    async def run() -> None:
        async with httpx.AsyncClient(transport=httpx.MockTransport(handler), follow_redirects=False) as client:
            service = DanmakuService(repository, danmaku_ports(monitor), client)
            with pytest.raises(RuntimeError):
                await service._refresh_comments(1234)
            await service.close()

    asyncio.run(run())
    assert repository.acquire_lease("danmaku-comments:1234", "after-failure", 1) is True


def test_soft_expired_cache_returns_immediately_then_refreshes_incrementally(tmp_path: Path) -> None:
    video = tmp_path / "video.mkv"
    video.write_bytes(b"video")
    repository = StateRepository(tmp_path / "state.db")
    repository.initialize()
    monitor = FakeMonitor(tmp_path, video)
    now = time.time()
    repository.set_cache(
        "dandan_comments",
        "1234",
        {
            "episode_id": 1234,
            "comments": [{"cid": 1, "time": 1, "mode": "rtl", "color": "#ffffff", "text": "cached"}],
            "count": 1,
            "fetched_at": now - SOFT_TTL_SECONDS - 1,
        },
        expires_at=now + HARD_TTL_SECONDS,
        ts=now - SOFT_TTL_SECONDS - 1,
    )
    seen_from: list[str] = []

    def handler(request: httpx.Request) -> httpx.Response:
        if request.headers.get("X-Signature") == DandanplayClient.signature(
            "test-app", int(request.headers["X-Timestamp"]), request.url.path, "bad"
        ):
            return httpx.Response(403)
        seen_from.append(request.url.params.get("from", ""))
        return httpx.Response(
            200,
            json={"comments": [{"cid": 2, "p": "2,1,16777215,u", "m": "fresh"}]},
        )

    async def run() -> tuple[dict[str, Any], dict[str, Any]]:
        async with httpx.AsyncClient(transport=httpx.MockTransport(handler), follow_redirects=False) as client:
            service = DanmakuService(repository, danmaku_ports(monitor), client)
            value, cache = await service._comments(1234)
            await asyncio.gather(*tuple(service._tasks))
            await service.close()
            return value, cache

    value, cache = asyncio.run(run())
    assert value["count"] == 1
    assert cache == {
        "hit": True,
        "age_seconds": pytest.approx(SOFT_TTL_SECONDS + 1, abs=2),
        "stale": True,
        "refreshing": True,
        "expires_at": pytest.approx(now + HARD_TTL_SECONDS, abs=2),
    }
    assert seen_from == ["1"]
    refreshed = repository.get_cache_entry("dandan_comments", "1234")
    assert refreshed is not None
    assert refreshed["value"]["count"] == 2


def test_hard_expired_comments_fall_back_to_stale_cache_on_upstream_failure(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    video = tmp_path / "video.mkv"
    video.write_bytes(b"video")
    repository = StateRepository(tmp_path / "state.db")
    repository.initialize()
    monitor = FakeMonitor(tmp_path, video)
    now = time.time()
    repository.set_cache(
        "dandan_comments",
        "1234",
        {
            "episode_id": 1234,
            "comments": [{"cid": 1, "time": 1, "mode": "rtl", "color": "#ffffff", "text": "stale"}],
            "count": 1,
            "fetched_at": now - HARD_TTL_SECONDS - 10,
        },
        expires_at=now - 1,
        ts=now - HARD_TTL_SECONDS - 10,
    )
    monkeypatch.setattr(DandanplayClient, "MAX_ATTEMPTS", 1)

    def handler(_request: httpx.Request) -> httpx.Response:
        return httpx.Response(503)

    async def run() -> tuple[dict[str, Any], dict[str, Any]]:
        async with httpx.AsyncClient(transport=httpx.MockTransport(handler), follow_redirects=False) as client:
            service = DanmakuService(repository, danmaku_ports(monitor), client)
            result = await service._comments(1234)
            await service.close()
            return result

    value, cache = asyncio.run(run())
    assert value["comments"][0]["text"] == "stale"
    assert cache["hit"] is True
    assert cache["stale"] is True
    assert "Dandanplay request failed" in cache["error"]


def test_expired_match_falls_back_to_stale_cache_on_upstream_failure(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    video = tmp_path / "Test Anime S01E02.mkv"
    video.write_bytes(b"video" * 128)
    repository = StateRepository(tmp_path / "state.db")
    repository.initialize()
    monitor = FakeMonitor(tmp_path, video)
    fingerprint = "stale-match"
    cached = {
        "state": "matched",
        "selected": {"episode_id": 1234, "anime_title": "Test Anime", "episode_title": "Episode 2", "shift": 0},
        "candidates": [],
        "matched_at": time.time() - HARD_TTL_SECONDS,
    }
    repository.set_cache("dandan_match", fingerprint, cached, expires_at=time.time() - 1)
    monkeypatch.setattr(DandanplayClient, "MAX_ATTEMPTS", 1)

    def handler(_request: httpx.Request) -> httpx.Response:
        return httpx.Response(503)

    async def run() -> dict[str, Any]:
        async with httpx.AsyncClient(transport=httpx.MockTransport(handler), follow_redirects=False) as client:
            service = DanmakuService(repository, danmaku_ports(monitor), client)
            value = await service._match_locked(1, 2, {}, video, fingerprint)
            await service.close()
            return value

    assert asyncio.run(run()) == cached


def test_pending_match_cache_uses_short_ttl(tmp_path: Path) -> None:
    """Pending (needs_selection) match cache must use a short TTL: dandan
    often publishes a new episode's comment library hours after broadcast,
    so a 30-day cache would keep the miss locked in (prod: Slime S4E95)."""
    video = tmp_path / "Test Anime S01E02.mkv"
    video.write_bytes(b"video" * 128)
    repository = StateRepository(tmp_path / "state.db")
    repository.initialize()
    monitor = FakeMonitor(tmp_path, video)

    def handler(_request: httpx.Request) -> httpx.Response:
        # Weak candidate: title association matches but the episode number
        # does not -> no auto selection, state=needs_selection.
        return httpx.Response(200, json={"success": True, "isMatched": False, "matches": [
            {"episodeId": 777, "animeTitle": "Test Anime OAD", "episodeTitle": "Episode 1", "shift": 0},
        ]})

    async def run() -> None:
        async with httpx.AsyncClient(transport=httpx.MockTransport(handler), follow_redirects=False) as client:
            service = DanmakuService(repository, danmaku_ports(monitor), client)
            value = await service._match_locked(1, 2, {}, video, "fingerprint-pending")
            await service.close()
            assert value["state"] == "needs_selection"

    asyncio.run(run())
    cache = repository.get_cache_entry("dandan_match", "fingerprint-pending")
    assert cache is not None
    ttl = float(cache["expires_at"]) - time.time()
    assert ttl <= 12 * 60 * 60 + 5, f"pending match TTL should be ~12h, got {ttl:.0f}s"


def test_matched_match_cache_keeps_long_ttl(tmp_path: Path) -> None:
    video = tmp_path / "Test Anime S01E03.mkv"
    video.write_bytes(b"video" * 128)
    repository = StateRepository(tmp_path / "state.db")
    repository.initialize()
    monitor = FakeMonitor(tmp_path, video)

    def handler(_request: httpx.Request) -> httpx.Response:
        return httpx.Response(200, json={"success": True, "isMatched": True, "matches": [
            {"episodeId": 1234, "animeTitle": "Test Anime", "episodeTitle": "Episode 3", "shift": 0},
        ]})

    async def run() -> None:
        async with httpx.AsyncClient(transport=httpx.MockTransport(handler), follow_redirects=False) as client:
            service = DanmakuService(repository, danmaku_ports(monitor), client)
            value = await service._match_locked(1, 3, {}, video, "fingerprint-matched")
            await service.close()
            assert value["state"] == "matched"

    asyncio.run(run())
    cache = repository.get_cache_entry("dandan_match", "fingerprint-matched")
    assert cache is not None
    ttl = float(cache["expires_at"]) - time.time()
    assert HARD_TTL_SECONDS - 5 <= ttl <= HARD_TTL_SECONDS + 5


def test_match_survives_video_without_probeable_duration(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    video = tmp_path / "Prealloc S01E01.mkv"
    video.write_bytes(b"\x00" * 1024)
    repository = StateRepository(tmp_path / "state.db")
    repository.initialize()

    class NoDurationMonitor(FakeMonitor):
        def video_duration_seconds(self, _path: Path) -> float | None:
            return None

    monkeypatch.setattr(DandanplayClient, "MAX_ATTEMPTS", 1)

    def handler(_request: httpx.Request) -> httpx.Response:
        return httpx.Response(503)

    async def run() -> None:
        async with httpx.AsyncClient(transport=httpx.MockTransport(handler), follow_redirects=False) as client:
            service = DanmakuService(repository, danmaku_ports(NoDurationMonitor(tmp_path, video)), client)
            try:
                await service._match_locked(1, 1, {}, video, "zero-filled-fingerprint")
            finally:
                await service.close()

    # Before the guard this crashed with TypeError(int(None)) and took the
    # whole player page down; now the upstream failure surfaces normally.
    with pytest.raises(DandanplayError):
        asyncio.run(run())


def test_danmaku_match_and_refresh_return_404_for_missing_video(tmp_path: Path) -> None:
    config = AppConfig(
        app_releases_dir=tmp_path / "app-releases",
        root_dir=tmp_path,
        legacy_module=ROOT / "ab_bangumi_monitor.py",
        state_db=tmp_path / "state.db",
        frontend_dist=ROOT / "frontend-dist",
        upload_dir=tmp_path / "uploads",
        host="127.0.0.1",
        port=0,
        worker_poll_seconds=0.25,
        worker_concurrency=2,
        public_https=False,
    )
    with TestClient(create_app(config), base_url="http://testserver") as client:
        assert client.post(
            "/api/auth/setup",
            json={"username": "owner", "password": "correct-password"},
        ).status_code == 200
        runtime = client.app.state.runtime
        graph_for(runtime).app_settings.update_from_payload(
            {"danmaku": {"enabled": True, "app_id": "test-app", "app_secret_2": "good", "version": "1.0"}}
        )
        missing = tmp_path / "Missing Show S01E01.mkv"
        graph_for(runtime).settings.downloads_host = tmp_path
        from dataclasses import replace
        runtime.danmaku = replace(runtime.danmaku, video=lambda *_args: {
            "file": {"path": str(missing), "name": missing.name}
        })
        client.app.state.danmaku.capabilities = runtime.danmaku

        match = client.post(
            "/api/v1/danmaku/match",
            json={"bangumi_id": 1, "episode": 1, "file": 0, "episode_id": 1234},
        )
        assert match.status_code == 404
        assert match.json()["detail"] == "视频文件不存在"

        refresh = client.post(
            "/api/v1/danmaku/refresh",
            json={"bangumi_id": 1, "episode": 1, "file": 0},
        )
        assert refresh.status_code == 404
        assert refresh.json()["detail"] == "视频文件不存在"


def test_refresh_comments_waits_past_lease_ttl(tmp_path: Path) -> None:
    video = tmp_path / "video.mkv"
    video.write_bytes(b"video")
    repository = StateRepository(tmp_path / "state.db")
    repository.initialize()
    # A competing process holds the full 45s lease and publishes its cache
    # write late; the waiter must observe the fresh value instead of raising.
    assert repository.acquire_lease("danmaku-comments:777", "other-process", 45) is True

    def late_writer() -> None:
        time.sleep(0.75)
        repository.set_cache(
            "dandan_comments",
            "777",
            {
                "episode_id": 777,
                "comments": [{"cid": 1, "time": 1, "mode": "rtl", "color": "#ffffff", "text": "late"}],
                "count": 1,
                "fetched_at": time.time(),
            },
            expires_at=time.time() + HARD_TTL_SECONDS,
        )

    async def run() -> dict[str, Any]:
        writer = threading.Thread(target=late_writer)
        writer.start()
        async with httpx.AsyncClient(
            transport=httpx.MockTransport(lambda _request: httpx.Response(503))
        ) as client:
            service = DanmakuService(repository, danmaku_ports(FakeMonitor(tmp_path, video)), client)
            try:
                return await service._refresh_comments(777, force_refresh=True)
            finally:
                await service.close()
                writer.join(timeout=5)

    value = asyncio.run(run())
    assert value["count"] == 1
    assert value["comments"][0]["text"] == "late"


def test_unique_hash_match_loads_comments_when_catalog_lookup_is_unavailable(tmp_path: Path) -> None:
    video = tmp_path / 'unique.mkv'
    video.write_bytes(b'video')
    repository = StateRepository(tmp_path / 'state.db')
    repository.initialize()
    monitor = FakeMonitor(tmp_path, video)

    def unavailable(_identifier):
        raise OSError('catalog unavailable')
    monitor.status_item_by_id = unavailable

    def handler(request: httpx.Request) -> httpx.Response:
        if request.url.path == '/api/v2/match':
            return httpx.Response(200, json={'isMatched': True, 'matches': [
                {'episodeId': 1234, 'animeTitle': 'Unique', 'episodeTitle': '2', 'shift': 1.5},
            ]})
        if request.url.path == '/api/v2/comment/1234':
            return httpx.Response(200, json={'comments': [{'cid': 1, 'p': '3,1,255,u', 'm': 'hello'}]})
        raise AssertionError('unexpected request')

    async def run():
        async with httpx.AsyncClient(transport=httpx.MockTransport(handler)) as client:
            service = DanmakuService(repository, danmaku_ports(monitor), client)
            result = await service.get('viewer', 1, 2, 0)
            await service.close()
            return result

    result = asyncio.run(run())
    assert result['state'] == 'ready'
    assert result['episode_id'] == 1234
    assert result['comments'] == [{'cid': 1, 'time': 4.5, 'mode': 'rtl', 'color': '#0000ff', 'text': 'hello'}]


def test_fallback_title_lookup_does_not_block_other_async_work(tmp_path: Path) -> None:
    video = tmp_path / 'fallback.mkv'
    video.write_bytes(b'video')
    repository = StateRepository(tmp_path / 'state.db')
    repository.initialize()
    monitor = FakeMonitor(tmp_path, video)
    entered, release = threading.Event(), threading.Event()

    def title_lookup(_identifier):
        entered.set()
        if not release.wait(2):
            raise TimeoutError('event loop blocked by catalog lookup')
        return {'title': 'Test Anime', 'raw_title': 'Test Anime'}
    monitor.status_item_by_id = title_lookup

    def handler(request: httpx.Request) -> httpx.Response:
        if request.url.path == '/api/v2/match':
            return httpx.Response(200, json={'isMatched': False, 'matches': []})
        if request.url.path == '/api/v2/search/episodes':
            return httpx.Response(200, json={'animes': [{'animeTitle': 'Test Anime', 'episodes': [
                {'episodeId': 4321, 'episodeTitle': 'Episode 2'},
            ]}]})
        if request.url.path == '/api/v2/comment/4321':
            return httpx.Response(200, json={'comments': [{'cid': 2, 'p': '3,1,255,u', 'm': 'fallback'}]})
        raise AssertionError('unexpected request')

    async def run():
        async with httpx.AsyncClient(transport=httpx.MockTransport(handler)) as client:
            service = DanmakuService(repository, danmaku_ports(monitor), client)
            task = asyncio.create_task(service.get('viewer', 1, 2, 0))
            try:
                assert await asyncio.to_thread(entered.wait, 2)
                # This coroutine must run while the real title callback waits.
                await asyncio.sleep(0)
                release.set()
                result = await task
                assert result['episode_id'] == 4321
                assert result['comments'][0]['text'] == 'fallback'
            finally:
                release.set()
                await service.close()

    asyncio.run(run())


def test_cancelled_fallback_lookup_releases_match_lock_without_late_cache_write(tmp_path: Path) -> None:
    video = tmp_path / 'cancelled.mkv'
    video.write_bytes(b'video')
    repository = StateRepository(tmp_path / 'state.db')
    repository.initialize()
    monitor = FakeMonitor(tmp_path, video)
    entered, release, finished = threading.Event(), threading.Event(), threading.Event()

    def title_lookup(_identifier):
        entered.set()
        try:
            assert release.wait(5)
            return {'title': 'Test Anime'}
        finally:
            finished.set()
    monitor.status_item_by_id = title_lookup

    async def run():
        from ab_monitor.services.danmaku import video_fingerprint
        fingerprint = video_fingerprint(video)
        async with httpx.AsyncClient(transport=httpx.MockTransport(
            lambda _request: httpx.Response(200, json={'isMatched': False, 'matches': []})
        )) as client:
            service = DanmakuService(repository, danmaku_ports(monitor), client)
            task = asyncio.create_task(service.get('viewer', 1, 2, 0))
            try:
                assert await asyncio.to_thread(entered.wait, 2)
                lock = await service._lock(f'match:{fingerprint}')
                assert lock.locked()
                task.cancel()
                with pytest.raises(asyncio.CancelledError):
                    await task
                await asyncio.wait_for(lock.acquire(), 1)
                lock.release()
                release.set()
                assert await asyncio.to_thread(finished.wait, 2)
                assert repository.get_cache_entry('dandan_match', fingerprint) is None
            finally:
                release.set()
                await service.close()

    asyncio.run(run())


def test_match_endpoint_rejection_falls_back_to_episode_search(tmp_path: Path) -> None:
    video = tmp_path / "Test Anime - 04.mkv"
    video.write_bytes(b"video-bytes")
    repository = StateRepository(tmp_path / "state.db")
    repository.initialize()
    monitor = FakeMonitor(tmp_path, video)
    monitor.app_settings.value["app_secret_1"] = "good"
    monitor.app_settings.value["app_secret_2"] = ""
    calls: list[str] = []

    def handler(request: httpx.Request) -> httpx.Response:
        calls.append(request.url.path)
        if request.url.path == "/api/v2/match":
            return httpx.Response(200, json={"success": False, "errorMessage": "参数不符合规则"})
        if request.url.path == "/api/v2/search/episodes":
            return httpx.Response(200, json={"success": True, "animes": [{
                "animeTitle": "Test Anime",
                "episodes": [{"episodeId": 4321, "episodeTitle": "第4话"}],
            }]})
        if request.url.path == "/api/v2/comment/4321":
            return httpx.Response(200, json={"count": 1, "comments": [
                {"cid": 77, "p": "1.5,1,16777215,u", "m": "fallback ok"},
            ]})
        raise AssertionError(f"unexpected path: {request.url.path}")

    async def run() -> dict[str, Any]:
        async with httpx.AsyncClient(transport=httpx.MockTransport(handler), follow_redirects=False) as client:
            service = DanmakuService(repository, danmaku_ports(monitor), client)
            result = await service.get("viewer", 1, 4, 0)
            await service.close()
            return result

    payload = asyncio.run(run())
    assert payload["state"] == "ready"
    assert payload["episode_id"] == 4321
    assert payload["comments"][0]["text"] == "fallback ok"
    assert "/api/v2/match" in calls
    assert "/api/v2/search/episodes" in calls


def test_background_polls_never_wait_for_or_duplicate_an_active_match(tmp_path, monkeypatch):
    path = tmp_path / "video.mkv"
    path.write_bytes(b"episode")
    repository = StateRepository(tmp_path / "state.db")
    repository.initialize()

    async def run():
        started = asyncio.Event()
        release = asyncio.Event()
        attempts = []

        async def slow_match(*args, **kwargs):
            attempts.append(args)
            started.set()
            await release.wait()

        async with httpx.AsyncClient() as client:
            service = DanmakuService(repository, danmaku_ports(FakeMonitor(tmp_path, path)), client)
            monkeypatch.setattr(service, "_match", slow_match)
            try:
                first = await service.get("viewer", 1, 1, 0, background=True)
                assert first["state"] == "matching"
                await asyncio.wait_for(started.wait(), 1)
                polls = asyncio.gather(*(service.get(str(i), 1, 1, 0, background=True) for i in range(8)))
                results = await asyncio.wait_for(polls, 1)
                assert all(row["state"] == "matching" for row in results)
                assert len(attempts) == 1
                assert len(service._tasks) == 1
                release.set()
                await asyncio.gather(*service._tasks)
                assert (await service.get("viewer", 1, 1, 0, background=True))["state"] == "matching"
                await asyncio.sleep(0)
                assert len(attempts) == 2
            finally:
                await service.close()
            assert not service._tasks
            assert not service._background_matches

    asyncio.run(run())


def test_matching_and_manual_choice_are_scoped_to_kind_even_for_the_same_path(tmp_path, monkeypatch):
    from dataclasses import replace

    video = tmp_path / "shared.mkv"
    video.write_bytes(b"video")
    repository = StateRepository(tmp_path / "state.db")
    repository.initialize()
    calls = []

    def select(series, episode, file, kind="tv"):
        calls.append(kind)
        return {"file": {"path": video, "name": video.name}, "item": {"title": "Test Anime"}}

    async def match(request):
        return {"isMatched": False, "matches": [
            {"episodeId": 71, "animeTitle": "Test Anime", "episodeTitle": "第1话"},
            {"episodeId": 72, "animeTitle": "Test Anime", "episodeTitle": "OVA 1"},
        ]}

    async def comments(episode_id, **kwargs):
        return {"comments": [{"time": 1, "text": str(episode_id)}]}, {}

    async def exercise():
        async with httpx.AsyncClient() as client:
            ports = replace(danmaku_ports(FakeMonitor(tmp_path, video)), video=select)
            service = DanmakuService(repository, ports, client)
            monkeypatch.setattr(service, "client", lambda: SimpleNamespace(match=match))
            monkeypatch.setattr(service, "_comments", comments)
            assert (await service.get("u", 7, 1, 0))["episode_id"] == 71
            special = await service.get("u", 7, 1, 0, episode_kind="sp")
            assert special["state"] == "needs_selection"
            chosen = await service.choose_match("u", 7, 1, 0, 72, episode_kind="sp")
            assert chosen["episode_id"] == 72
            assert (await service.get("u", 7, 1, 0))["episode_id"] == 71
            assert (await service.get("u", 7, 1, 0, episode_kind="sp", force=True))["episode_id"] == 72
            assert calls == ["tv", "sp", "sp", "sp", "tv", "sp"]

            async def no_comment_fetch(*args, **kwargs):
                raise AssertionError("Resolving a destination must not download comments")

            monkeypatch.setattr(service, "_comments", no_comment_fetch)
            assert await service.send_episode_id("u", 7, 1, 0, "sp") == 72
            assert await service.send_episode_id("another", 7, 1, 0, "sp") is None
            assert await service.send_episode_id("u", 7, 1, 0, "tv") == 71
            await service.close()

    asyncio.run(exercise())


def test_danmaku_kind_routes_validate_before_selecting_and_preserve_permissions(tmp_path, monkeypatch):
    from test_metadata_callers import config_for

    with TestClient(create_app(config_for(tmp_path)), base_url="http://testserver") as client:
        assert client.get("/api/v1/danmaku?bangumi_id=1&episode=1").status_code == 401
        assert client.post("/api/auth/setup", json={"username": "owner", "password": "correct-password"}).is_success
        seen = []

        async def record(*args, **kwargs):
            seen.append(kwargs)
            return {"ok": True}

        service = client.app.state.danmaku
        monkeypatch.setattr(service, "get", record)
        monkeypatch.setattr(service, "choose_match", record)
        params = {"bangumi_id": 1, "episode": 1, "file": 0}
        assert client.get("/api/v1/danmaku", params=params).is_success
        assert client.get("/api/v1/danmaku", params={**params, "kind": "sp", "background": 1}).is_success
        assert client.get("/api/v1/danmaku", params={**params, "kind": "all"}).status_code == 422
        for route in ("match", "refresh"):
            body = {**params, "episode_id": 3}
            assert client.post("/api/v1/danmaku/" + route, json={**body, "episode_kind": "sp"}).is_success
            assert client.post("/api/v1/danmaku/" + route, json={**body, "episode_kind": "all"}).status_code == 422
        assert seen == [{"background": False, "episode_kind": "tv"}, {"background": True, "episode_kind": "sp"},
                        {"episode_kind": "sp"}, {"force": True, "episode_kind": "sp"}]


def test_season_search_requires_a_unique_title_and_ordinary_episode(tmp_path, monkeypatch):
    from unittest.mock import AsyncMock

    video = tmp_path / "series.mkv"
    video.write_bytes(b"video")
    repository = StateRepository(tmp_path / "state.db")
    repository.initialize()
    statuses = [{"episode": 1, "kind": "sp"}, {"episode": "bad"}, {"episode": 0},
                {"episode": "1.5"}, {"episode": 13}, {"episode": 14}]
    metadata = {"item": {"episode_statuses": statuses}}

    def group(name, *pairs):
        return {"animeTitle": name, "episodes": [
            {"episodeId": number, "episodeTitle": title} for number, title in pairs
        ]}

    async def exercise():
        async with httpx.AsyncClient() as client:
            service = DanmakuService(repository, danmaku_ports(FakeMonitor(tmp_path, video)), client)
            provider = AsyncMock()
            monkeypatch.setattr(service, "client", lambda: provider)
            unrelated = group("Other", (100, "第2话"))
            ambiguous = group("Series", (200, "第2话"), (201, "第2话"))
            special = group("Series", (202, "第2话 OVA"), (203, "第2话 SP1"))
            for groups in ([unrelated], [unrelated, ambiguous], [special], [ambiguous, special]):
                provider.search_episodes.return_value = {"animes": groups}
                assert not await service._season_aligned_candidates(["Series"], 14, metadata)
            provider.search_episodes.return_value = {"animes": [
                unrelated, special, group("Series", (302, "第3话"), (301, "EP 2")),
            ]}
            aligned = await service._season_aligned_candidates(["Series"], 14, metadata)
            assert aligned[0]["episode_id"] == 301
            assert not await service._season_aligned_candidates(["Series"], 14.5, metadata)
            await service.close()

    asyncio.run(exercise())

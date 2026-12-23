"""Modern services must operate with declared ports and a poisoned old core."""
from __future__ import annotations

import copy
import io
import json
import threading
import time
from pathlib import Path
from types import SimpleNamespace
from typing import Any

import pytest
from ab_monitor.integrations.legacy import SqliteCacheAdapter
from ab_monitor.integrations.tmdb import TmdbClient
from ab_monitor.outbound_proxy import CONFIG_KEY
from ab_monitor.repositories.state import StateRepository
from ab_monitor.services.episode_queue import EpisodeQueuePrioritizer
from ab_monitor.services.proxy_settings import ProxySettingsService


class PoisonMonitor:
    def __getattribute__(self, name: str) -> Any:
        raise AssertionError(f"old core access is forbidden: {name}")


class Configuration:
    def __init__(self, value: dict[str, Any]) -> None:
        self.value = copy.deepcopy(value)

    def private_payload(self) -> dict[str, Any]:
        return copy.deepcopy(self.value)

    def patch_services(self, values: dict[str, Any]) -> dict[str, Any]:
        self.value.setdefault("services", {}).update(copy.deepcopy(values))
        return self.private_payload()


def storage(tmp_path: Path) -> tuple[StateRepository, SqliteCacheAdapter]:
    repository = StateRepository(tmp_path / "state.db")
    repository.initialize()
    return repository, SqliteCacheAdapter(repository)


def test_web_catalog_downloads_and_notifications_use_explicit_ports(tmp_path: Path) -> None:
    from dataclasses import replace

    from ab_monitor.config import AppConfig
    from ab_monitor.main import create_app
    from fastapi.testclient import TestClient

    repository, cache = storage(tmp_path)
    payload = {"items": [{"id": 42, "title": "synthetic", "cover_remote": "https://covers.example/a.jpg",
        "episode_statuses": [{"episode": 1, "status": "downloading", "qb_tasks": [{"hash": "synthetic"}]}]}]}
    repository.save_status(payload, time.time())
    actor = {"id": "web-capability-owner", "username": "owner", "role": "admin"}
    auth = SimpleNamespace(COOKIE_NAME="session", verify_session=lambda token: actor,
                           has_permission=lambda user, name: True, is_admin=lambda user: True)
    calls: list[str] = []
    runtime = SimpleNamespace(repository=repository, cache=cache, media_library=None, web_auth=auth,
        web_catalog=SimpleNamespace(source=SimpleNamespace(snapshot=lambda **kwargs: copy.deepcopy(payload)),
            revision=lambda: 0, annotate=lambda value, user: value),
        download_status=SimpleNamespace(torrents=lambda: [{"hash": "synthetic", "size": 10, "completed": 5,
            "state": "downloading", "dlspeed": 1}], aggregate=lambda tasks: {"ratio": .5, "download_speed": 1},
            save_path_matches=None,
            same_episode=lambda left, right: left == right),
        web_playback=SimpleNamespace(cached_cover=lambda remote: "/static/test-cover.jpg"),
        notifications=SimpleNamespace(list=lambda user: {"items": []},
            read=lambda body, user: calls.append(user["id"]) or {"ok": True}),
        monitor=PoisonMonitor(), legacy=PoisonMonitor(), auth=PoisonMonitor(), settings=PoisonMonitor())
    config = replace(AppConfig.from_env(), root_dir=tmp_path, state_db=tmp_path / "state.db")
    app = create_app(config)
    app.state.runtime = runtime
    client = TestClient(app)
    response = client.get("/api/v1/catalog", headers={"Accept-Encoding": "identity"})
    assert response.status_code == 200 and response.json()["items"][0]["cover"] == "/static/test-cover.jpg"
    response = client.get("/api/v1/downloads/active")
    assert response.status_code == 200 and response.json()["items"][0]["progress"]["ratio"] == .5
    response = client.get("/api/v1/library/42/episodes/1/download")
    assert response.status_code == 200 and response.json()["progress"]["ratio"] == .5
    assert client.get("/api/v1/notifications").json() == {"items": []}
    response = client.post("/api/v1/notifications/read", json={"ids": []})
    assert response.status_code == 200 and calls == [actor["id"]]
    client.close()


def test_web_push_config_merge_preserves_another_runtime_settings(tmp_path: Path) -> None:
    from dataclasses import replace

    from ab_monitor.config import AppConfig
    from ab_monitor.integrations.legacy import build_runtime

    config = replace(AppConfig.from_env(), root_dir=tmp_path, state_db=tmp_path / "state.db",
                     upload_dir=tmp_path / "uploads", app_releases_dir=tmp_path / "app-releases",
                     legacy_module=Path(__file__).resolve().parents[1] / "ab_bangumi_monitor.py")
    first = build_runtime(config, compatibility=False)
    second = build_runtime(config, compatibility=False)
    try:
        second.configuration.patch_services({"other_session_setting": "preserve"})
        first.web_push.save_config({"xiaomi": {"app_secret": "synthetic"}})
        value = second.repository.load_settings()
        assert value["services"]["other_session_setting"] == "preserve"
        assert value["push"]["xiaomi"]["app_secret"] == "synthetic"
        second.web_push.save_config({"vivo": {"app_id": "synthetic"}})
        first.web_push.save_config({"xiaomi": {"app_secret": None}})
        value = first.repository.load_settings()
        assert value["push"]["vivo"]["app_id"] == "synthetic"
        assert "app_secret" not in value["push"]["xiaomi"]
    finally:
        first.close()
        second.close()
        first.repository.engine.dispose()
        second.repository.engine.dispose()


def test_media_library_uses_declared_metadata_and_root_capabilities(tmp_path: Path) -> None:
    from ab_monitor.capabilities.metadata import TmdbCapabilities
    from ab_monitor.services.media_library import MediaLibraryService

    repository, cache = storage(tmp_path)
    root_path = tmp_path / "library"
    root_path.mkdir()
    applied: list[tuple[str, str, bool]] = []
    roots = SimpleNamespace(host_path=lambda: root_path, downloader_path=lambda: "/downloads",
                            ab_sync_ready=lambda: True,
                            apply=lambda host, downloader, sync_external: applied.append((host, downloader, sync_external)))
    metadata = SimpleNamespace(search_subject=lambda query, force_refresh=False: {"data": [
        {"id": 42, "name_cn": "测试作品", "platform": "TV", "date": "2026-01-01"} ]})
    configuration = Configuration({"services": {}, "ai": {}})
    capabilities = SimpleNamespace(roots=roots, bangumi=metadata, cache=cache, configuration=configuration,
                                   provider_identity=lambda row: {"identity_checked": True})
    runtime = SimpleNamespace(repository=repository, media_catalog=capabilities,
                              tmdb=TmdbCapabilities(configuration, cache, object()),
                              monitor=PoisonMonitor(), legacy=PoisonMonitor())
    service = MediaLibraryService(runtime)
    primary = service.apply_primary_to_runtime(sync_external=False)
    assert applied == [(str(root_path), "/downloads", False)]
    assert service.validate_root(primary["id"])["ab_sync_ready"]
    candidates = service._bangumi_candidates({"title": "测试作品", "season": 1, "installment_kind": "tv"})
    assert candidates[0]["provider_id"] == "42"
    assert service.enrich_catalog({"items": [{"id": 42, "title": "测试作品"}]})["items"][0]["identity_checked"]


def test_worker_refresh_and_prefetch_do_not_receive_old_core(tmp_path: Path) -> None:
    from ab_monitor.worker import Worker

    repository, cache = storage(tmp_path)
    repository.save_status({"items": [{"cover_remote": "https://covers.example/a.jpg"}]}, time.time())
    operations: list[str] = []
    refresh = SimpleNamespace(interval_seconds=lambda: 10, begin=lambda: operations.append("begin"),
                              run=lambda: operations.append("refresh"), error=lambda: None)
    covers = SimpleNamespace(prefetch_cover=lambda remote: operations.append(remote) or True)
    maintenance = SimpleNamespace(refresh=refresh, covers=covers,
                                  prefetch_calendar=lambda: operations.append("calendar"))
    worker = Worker.__new__(Worker)
    worker.stop_event = threading.Event()
    worker.runtime = SimpleNamespace(repository=repository, cache=cache, maintenance=maintenance,
                                     monitor=PoisonMonitor(), legacy=PoisonMonitor(), settings=PoisonMonitor())
    worker.owner = "worker-port-test"
    worker._refresh_thread = None
    worker.last_refresh = worker.last_prefetch = 0.0
    worker.refresh_status()
    worker.prefetch()
    worker._refresh_thread.join(1)
    worker.refresh_status()  # Nonblocking controller collects the finished result.
    record = json.loads(repository.get_meta("refresh_state"))
    assert record["ok"] and not record["timed_out"] and record["finished_at"]
    assert operations == ["begin", "refresh", "calendar", "https://covers.example/a.jpg"]


def test_worker_media_cover_failure_is_cached_without_old_core(tmp_path: Path) -> None:
    from ab_monitor.worker import Worker

    repository, cache = storage(tmp_path)
    requested: list[str] = []
    covers = SimpleNamespace(cached_cover_url=lambda remote, fetch_missing: remote,
                             prefetch_cover=lambda remote: requested.append(remote) or False)
    library = SimpleNamespace(repository=SimpleNamespace(list_items=lambda: [
        {"metadata": {"images": {"large": "https://covers.example/missing.jpg"}}}]))
    worker = Worker.__new__(Worker)
    worker.stop_event = threading.Event()
    worker.runtime = SimpleNamespace(repository=repository, cache=cache,
                                     maintenance=SimpleNamespace(covers=covers), media_library=library,
                                     monitor=PoisonMonitor(), legacy=PoisonMonitor())
    worker.last_media_cover_prefetch = 0.0
    worker._media_cover_cursor = 0
    worker.prefetch_media_cover()
    worker.last_media_cover_prefetch = 0.0
    worker.prefetch_media_cover()
    assert requested == ["https://covers.example/missing.jpg"]


def test_agent_metadata_tool_does_not_receive_old_core() -> None:
    from ab_monitor.agents.builtin_tools import SearchBangumiTool
    from ab_monitor.agents.contracts import AgentToolContext

    research = SimpleNamespace(metadata=SimpleNamespace(search_subject=lambda query: {"data": [{"id": 42, "name": query}]}))
    runtime = SimpleNamespace(research=research, monitor=PoisonMonitor(), legacy=PoisonMonitor())
    context = AgentToolContext(runtime=runtime, seen={"bangumi": set(), "mikan": set(), "local": set()})
    result = SearchBangumiTool(lambda value, limit: str(value or "")[:limit]).execute({"query": "test"}, context)
    assert result["results"][0]["bangumi_subject_id"] == 42 and context.seen["bangumi"] == {42}


def test_agent_subscription_action_receives_only_subscription_capabilities() -> None:
    from ab_monitor.agents.actions import AgentActionContext, MikanAutoSubscribeAction
    from job_domain_test_support import build_job_service

    follows = []
    subscriptions = SimpleNamespace(requirements=lambda: "1080p", filters=lambda: [],
                                    record_follow=lambda *args, **kwargs: follows.append((args, kwargs)))
    jobs = build_job_service()
    context = AgentActionContext(runtime=SimpleNamespace(subscriptions=subscriptions, jobs=jobs.capabilities(), monitor=PoisonMonitor()),
                                 repository=object(), proposal={"id": "p", "mikan_id": 42, "title": "test"},
                                 user={"id": "owner"}, queue_external_download=lambda *_args: {})
    result = MikanAutoSubscribeAction().confirm(context)
    assert result["job"]["type"] == "subscribe" and len(follows) == 1
    assert jobs.get(result["job"]["id"])["owner_id"] == "owner"


def test_agent_retry_action_receives_only_verified_retry_operation() -> None:
    from ab_monitor.agents.actions import AgentActionContext, RetryDownloadAction

    calls = []
    def retry(bangumi_id, episode, **kwargs):
        calls.append((bangumi_id, episode, kwargs))
        return {"ok": True, "hash": "synthetic"}
    context = AgentActionContext(runtime=SimpleNamespace(downloads=SimpleNamespace(retry=retry), monitor=PoisonMonitor()),
                                 repository=object(), proposal={"bangumi_id": 42, "episode": 1, "retry_source_hash": "verified"},
                                 user={"id": "owner"}, queue_external_download=lambda *_args: {})
    assert RetryDownloadAction(lambda value, limit: str(value or "")[:limit]).confirm(context)["ok"]
    assert calls == [(42, 1, {"source_url": None, "source_hash": "verified", "dry_run": False})]


def test_agent_service_catalog_and_image_cache_use_explicit_ports(tmp_path: Path) -> None:
    from ab_monitor.services.agent import AgentService
    from job_domain_test_support import inject_netdisk_test_ports

    repository, cache = storage(tmp_path)
    runtime = inject_netdisk_test_ports(SimpleNamespace(repository=repository))
    runtime.research = SimpleNamespace(catalog=SimpleNamespace(snapshot=lambda: {"items": []}))
    runtime.cache = cache
    runtime.configuration = Configuration({})
    runtime.monitor = PoisonMonitor()
    runtime.legacy = PoisonMonitor()
    service = AgentService(runtime)
    assert isinstance(service._taste_profile(), dict)
    images = service.store_agent_images("owner", ["data:image/png;base64,c3ludGhldGlj"])
    assert service.load_agent_images(images, "owner") == ["data:image/png;base64,c3ludGhldGlj"]
    assert service.load_agent_images(images, "other") == []


def test_episode_queue_uses_only_queue_capabilities(tmp_path: Path) -> None:
    repository, cache = storage(tmp_path)
    bumped: list[str] = []
    qb = SimpleNamespace(torrents=lambda: [{"hash": "synthetic", "state": "queuedDL", "added_on": time.time(), "progress": 0}],
                         top_priority=lambda value: bumped.append(value))
    capabilities = SimpleNamespace(configuration=Configuration({"services": {}}), cache=cache, qb=qb)
    runtime = SimpleNamespace(repository=repository, episode_queue=capabilities, monitor=PoisonMonitor())
    service = EpisodeQueuePrioritizer(runtime)
    first = service.run_once(owner="test", force=True)
    second = service.run_once(owner="test", force=True)
    assert first["bumped"] == 1 and second["bumped"] == 0
    assert bumped == ["synthetic"]


def test_tmdb_receives_only_metadata_ports_and_caches_results(tmp_path: Path) -> None:
    _repository, cache = storage(tmp_path)
    calls: list[tuple[str, float]] = []
    configuration = Configuration({"metadata": {"tmdb_enabled": True, "tmdb_bearer_token": "synthetic"}})

    def open_response(request: Any, *, purpose: str, timeout: float) -> io.BytesIO:
        calls.append((purpose, timeout))
        return io.BytesIO(json.dumps({"results": [{"id": 42, "media_type": "tv"}]}).encode())

    capabilities = SimpleNamespace(configuration=configuration, cache=cache,
                                   network=SimpleNamespace(open=open_response, timeout_seconds=30))
    client = TmdbClient(capabilities)
    assert client.search("test") == [{"id": 42, "media_type": "tv"}]
    assert client.search("test") == [{"id": 42, "media_type": "tv"}]
    assert calls == [("tmdb", 20)]


def test_proxy_configuration_uses_settings_port_with_poisoned_monitor(tmp_path: Path) -> None:
    repository, _cache = storage(tmp_path)
    refresh: list[str] = []
    configuration = Configuration({"services": {}, "ai": {}})
    runtime = SimpleNamespace(repository=repository, configuration=configuration,
                              refresh_proxy=lambda: refresh.append("refresh"), monitor=PoisonMonitor())
    service = ProxySettingsService(runtime)
    result = service.save({"enabled": False, "host": "", "password": "synthetic"})
    assert result["ok"] and "password" not in result
    assert refresh == ["refresh"]
    assert configuration.value["services"][CONFIG_KEY]["version"] >= 1


def test_server_port_uses_only_configuration_port() -> None:
    from ab_monitor.services.server_port import configured_port, save_port

    configuration = Configuration({"services": {}})
    runtime = SimpleNamespace(configuration=configuration, monitor=PoisonMonitor())
    assert configured_port(runtime) is None
    save_port(runtime, 9123)
    assert configured_port(runtime) == 9123


def test_builtin_proxy_configuration_does_not_touch_old_core(tmp_path: Path) -> None:
    from ab_monitor.services.builtin_proxy import BuiltinProxyManager

    configuration = Configuration({"services": {}})
    runtime = SimpleNamespace(configuration=configuration, repository=None, refresh_clients=lambda: None, monitor=PoisonMonitor())
    manager = BuiltinProxyManager(runtime, SimpleNamespace(root_dir=tmp_path))
    result = manager.save_settings({"enabled": False, "port": 18081})
    assert result["port"] == 18081 and not result["enabled"]


def test_smb_credentials_metadata_uses_only_configuration_port(tmp_path: Path) -> None:
    from ab_monitor.services.smb_mounts import SmbMountManager

    configuration = Configuration({"services": {"media_smb_credentials": {"1": {"username": "other"}}}})
    runtime = SimpleNamespace(configuration=configuration, monitor=PoisonMonitor())
    manager = SmbMountManager(runtime)
    operations: list[list[str]] = []
    manager._run = lambda args, **_kwargs: operations.append(args)
    manager.save_credentials(2, "synthetic", "synthetic-password")
    assert manager._credentials(1) == {"username": "other"}
    assert manager._credentials(2) == {"username": "synthetic", "domain": ""}
    assert "password" not in json.dumps(configuration.private_payload())
    assert operations[0][0] == "write-cred"


def test_retired_scheduler_ignores_download_control_ports(tmp_path: Path) -> None:
    from ab_monitor.services.stalled_downloads import StalledDownloadScheduler

    repository, _cache = storage(tmp_path)
    paused: list[str] = []
    qb = SimpleNamespace(
        torrents=lambda: [
            {"hash": "stalled", "state": "stalledDL", "added_on": 1, "progress": 0},
            {"hash": "viable", "state": "queuedDL", "progress": 0, "num_seeds": 1},
        ],
        server_state=lambda: {"connection_status": "connected"},
        pause=lambda value: paused.append(value), resume=lambda value: None,
    )
    capabilities = SimpleNamespace(configuration=Configuration({"services": {}}), qb=qb)
    runtime = SimpleNamespace(repository=repository, stalled_downloads=capabilities, monitor=PoisonMonitor())
    result = StalledDownloadScheduler(runtime, clock=lambda: 100000).run_once()
    assert result["status"] == "retired" and result["paused_now"] == 0 and paused == []


def test_duplicate_cleaner_receives_explicit_episode_parser(tmp_path: Path) -> None:
    from ab_monitor.services.duplicate_episodes import DuplicateEpisodeCleaner

    repository, _cache = storage(tmp_path)
    deleted: list[tuple[str, bool]] = []
    parsed_names: list[str] = []
    (tmp_path / "v2.mkv").write_bytes(b"file")
    qb = SimpleNamespace(
        torrents=lambda: [
            {"hash": "v1", "name": "[synthetic group] show 01", "save_path": "/downloads/synthetic", "content_path": "/downloads/synthetic/v1.mkv", "progress": 0},
            {"hash": "v2", "name": "[synthetic group] show 01 v2", "save_path": "/downloads/synthetic", "content_path": "/downloads/synthetic/v2.mkv", "progress": 1},
        ],
        torrent_files=lambda value: [{"name": f"{value}.mkv", "size": 4, "progress": 1}],
        delete=lambda value, *, delete_files: deleted.append((value, delete_files)),
    )
    # Default-off when configuration is empty: never deletes.
    off_capabilities = SimpleNamespace(
        configuration=Configuration({"services": {}}),
        qb=qb,
        extract_episode=lambda value: parsed_names.append(value) or 1,
        default_downloader_path=lambda: "/downloads",
        subscription_records=lambda: (
            [{"id": 1, "save_path": "/downloads/synthetic"}],
            [{"bangumi_id": 1, "qb_hash": "v1"}, {"bangumi_id": 1, "qb_hash": "v2"}],
        ),
        host_path=lambda path: tmp_path / "v2.mkv" if path.endswith(".mkv") else tmp_path,
    )
    off_runtime = SimpleNamespace(repository=repository, duplicate_episodes=off_capabilities, monitor=PoisonMonitor(), legacy=PoisonMonitor())
    assert DuplicateEpisodeCleaner(off_runtime).run_once(owner="test", force=True)["status"] == "disabled"
    assert deleted == []

    # Explicitly enabled with valid unique subscription ownership: invokes injected parser.
    on_capabilities = SimpleNamespace(
        configuration=Configuration({"services": {"duplicate_episode_cleanup_enabled": True}}),
        qb=qb,
        extract_episode=lambda value: parsed_names.append(value) or 1,
        default_downloader_path=lambda: "/downloads",
        subscription_records=lambda: (
            [{"id": 1, "save_path": "/downloads/synthetic"}],
            [{"bangumi_id": 1, "qb_hash": "v1"}, {"bangumi_id": 1, "qb_hash": "v2"}],
        ),
        host_path=lambda path: tmp_path / "v2.mkv" if path.endswith(".mkv") else tmp_path,
    )
    on_runtime = SimpleNamespace(repository=repository, duplicate_episodes=on_capabilities, monitor=PoisonMonitor(), legacy=PoisonMonitor())
    result = DuplicateEpisodeCleaner(on_runtime).run_once(owner="test", force=True)
    assert result["deleted"] == 1 and deleted == [("v1", True)] and parsed_names


def test_seeded_optimizer_path_mapping_uses_declared_paths(tmp_path: Path) -> None:
    from threading import Event

    from ab_monitor.services.seeded_media import SeededMediaOptimizer

    repository, _cache = storage(tmp_path)
    paths = SimpleNamespace(downloads_host=tmp_path, transcode_dir=tmp_path / "transcodes", ffmpeg_path="ffmpeg", ffprobe_path="ffprobe",
                            host_path=lambda value: tmp_path / value)
    capabilities = SimpleNamespace(configuration=Configuration({"services": {}}), qb=SimpleNamespace(), paths=paths)
    runtime = SimpleNamespace(repository=repository, seeded_media=capabilities, monitor=PoisonMonitor(), legacy=PoisonMonitor())
    service = SeededMediaOptimizer(runtime, Event())
    assert service._host_path("one.mkv") == tmp_path / "one.mkv"
    try:
        service._host_path("../outside.mkv")
    except ValueError:
        pass
    else:
        raise AssertionError("outside-root path was accepted")


def test_quark_configuration_and_password_use_explicit_ports(tmp_path: Path) -> None:
    from ab_monitor.services.quark import QuarkCliService

    repository, _cache = storage(tmp_path)
    configuration = Configuration({"services": {"quark_enabled": True, "future_setting": "preserved"}})
    capabilities = SimpleNamespace(configuration=configuration, openlist_password=lambda: "synthetic-keyfile-password",
                                   safe_segment=lambda value: value, download_root=lambda: str(tmp_path))
    runtime = SimpleNamespace(repository=repository, quark=capabilities,
                              monitor=PoisonMonitor(), legacy=PoisonMonitor())
    service = QuarkCliService(runtime)
    assert service.settings().openlist_admin_password == "synthetic-keyfile-password"
    service._persist_services({"quark_tv_device_id": "synthetic-device"})
    assert configuration.value["services"]["future_setting"] == "preserved"
    assert "synthetic-keyfile-password" not in json.dumps(configuration.value)


def test_pikpak_uses_proxy_transport_and_download_ports(tmp_path: Path) -> None:
    import pytest
    from ab_monitor.services.pikpak import PikPakError, PikPakService

    repository, _cache = storage(tmp_path)
    requests: list[str] = []
    enabled = [True]
    configuration = Configuration({"services": {"pikpak_enabled": True, "pikpak_refresh_token": "synthetic"}})
    capabilities = SimpleNamespace(configuration=configuration, proxy_ready=lambda: enabled[0],
                                   open_response=lambda request, timeout: requests.append(request.full_url) or io.BytesIO(b'{"ok":true}'),
                                   today=lambda: "2026-10-01", safe_segment=lambda value: value,
                                   download_root=lambda: str(tmp_path), torrents=lambda: [],
                                   magnet=lambda name, url, value: f"magnet:?xt=urn:btih:{value}&dn={name}")
    runtime = SimpleNamespace(repository=repository, pikpak=capabilities,
                              monitor=PoisonMonitor(), legacy=PoisonMonitor())
    service = PikPakService(runtime)
    assert service._request("GET", "https://example.invalid") == {"ok": True}
    info_hash = "0a" * 20
    assert service._magnet_for({"name": "synthetic"}, info_hash) == f"magnet:?xt=urn:btih:{info_hash}&dn=synthetic"
    assert not service._magnet_for({"name": "synthetic"}, info_hash[:3])
    assert service._today() == "2026-10-01"
    enabled[0] = False
    with pytest.raises(PikPakError, match="需要走代理"):
        service._request("GET", "https://example.invalid")
    assert len(requests) == 1
    assert service.run_offload_cycle()["status"] == "proxy_off"


def test_danmaku_uses_playback_read_port_and_preserves_path_guard(tmp_path: Path) -> None:
    import asyncio

    import httpx
    import pytest
    from ab_monitor.services.danmaku import DanmakuService

    repository, _cache = storage(tmp_path)
    root = tmp_path / "media"
    root.mkdir()
    video = root / "synthetic.mp4"
    video.write_bytes(b"synthetic-video")
    selected = [video]

    def ensure_media_file_path(target) -> Path:
        # 镜像 playback.sources 的守卫语义: 库内文件返回解析路径, 库外拒绝, 缺文件报不存在。
        resolved = Path(target).resolve()
        if resolved != root.resolve() and root.resolve() not in resolved.parents:
            raise ValueError("outside the media library")
        if not resolved.is_file():
            raise FileNotFoundError("媒体文件不存在")
        return resolved

    capabilities = SimpleNamespace(configuration=Configuration({"danmaku": {}}),
                                   downloads_root=lambda: root,
                                   video=lambda _id, _episode, _index: {"file": {"path": str(selected[0])}},
                                   ensure_media_file_path=ensure_media_file_path,
                                   catalog_item=lambda _id: {"title": "synthetic-title"}, duration=lambda _path: 12)
    async def check() -> None:
        async with httpx.AsyncClient() as client:
            service = DanmakuService(repository, capabilities, client)
            assert service.config() is not None
            assert service._titles(1) == ["synthetic-title"]
            _payload, path, fingerprint = await service._video(1, 1, 0)
            assert path == video and fingerprint
            selected[0] = tmp_path / "outside.mp4"
            selected[0].write_bytes(b"preserved")
            with pytest.raises(ValueError, match="outside the media library"):
                await service._video(1, 1, 0)
            await service.close()
    asyncio.run(check())


def test_credits_uses_only_metadata_and_cover_ports(tmp_path: Path) -> None:
    from ab_monitor.services.credits import BangumiCreditsService

    repository, _cache = storage(tmp_path)
    repository.save_status({"items": [{"id": 8, "bangumi_tv": {"subject": {"id": 100}}}]}, 100)
    requested: list[int] = []
    def characters(subject_id: int, force_refresh: bool = False) -> list[dict[str, Any]]:
        requested.append(subject_id)
        return [{"id": 1, "name": "synthetic-role", "actors": [{"id": 9, "name": "synthetic-person", "images": {"large": "https://example.invalid/person.png"}}]}]
    capabilities = SimpleNamespace(bangumi=SimpleNamespace(characters=characters),
                                   covers=SimpleNamespace(cached_cover_url=lambda remote, fetch_missing=False: "/cached/person.png"),
                                   catalog_item=lambda _id: None)
    runtime = SimpleNamespace(repository=repository, credits=capabilities,
                              monitor=PoisonMonitor(), legacy=PoisonMonitor())
    result = BangumiCreditsService(runtime).cast(8, fetch=True)
    assert result["state"] == "ready" and requested == [100]
    assert result["items"][0]["avatar"] == "/cached/person.png"


def test_transcode_supervision_uses_explicit_process_control_ports(tmp_path: Path) -> None:
    from ab_monitor.services.transcodes import TranscodeSupervisor

    clock = [100.0]
    key = "a" * 64
    active = {key}
    stopped: list[str] = []
    def stop(payload: dict[str, Any]) -> dict[str, Any]:
        stopped.append(payload["key"])
        active.discard(payload["key"])
        return {"stopped": True}
    capabilities = SimpleNamespace(directory=lambda: tmp_path, active_keys=lambda: set(active),
                                   read_status=lambda _key: {"status": "running"}, write_status=lambda _key, _value: None,
                                   process_running=lambda _key, _status: True, stop=stop, max_active=lambda: 2)
    supervisor = TranscodeSupervisor(capabilities, idle_seconds=10, startup_grace_seconds=0, clock=lambda: clock[0])
    assert supervisor.register(key, "synthetic-client")
    clock[0] += 11
    assert supervisor.reap_once() == [key]
    assert stopped == [key]
    supervisor.shutdown()


def test_qr_login_consumes_ticket_with_only_user_lookup_port(tmp_path: Path) -> None:
    import pytest
    from ab_monitor.services.qr_login import QrLoginError, QrLoginService

    repository, _cache = storage(tmp_path)
    looked_up: list[str] = []
    capabilities = SimpleNamespace(user_lookup=lambda user_id: looked_up.append(user_id) or {"id": user_id, "enabled": True})
    runtime = SimpleNamespace(repository=repository, qr_login=capabilities,
                              auth=PoisonMonitor(), monitor=PoisonMonitor(), legacy=PoisonMonitor())
    service = QrLoginService(runtime)
    ticket = service.start("synthetic device")
    assert service.inspect(ticket["ticket"], ticket["secret"])["state"] == "pending"
    assert service.approve(ticket["ticket"], ticket["secret"], "synthetic-user")["ok"]
    result = service.exchange(ticket["ticket"], ticket["secret"])
    assert result["state"] == "authenticated" and result["user"]["id"] == "synthetic-user"
    assert looked_up == ["synthetic-user"]
    with pytest.raises(QrLoginError, match="已经使用"):
        service.exchange(ticket["ticket"], ticket["secret"])


def test_bgm_progress_sync_uses_declared_identity_and_network_ports() -> None:
    import asyncio

    import httpx
    from ab_monitor.services.bgm_progress_sync import BgmProgressSync

    requests: list[tuple[str, str, dict[str, Any]]] = []
    async def request(method: str, url: str, **kwargs: Any) -> httpx.Response:
        requests.append((method, url, kwargs))
        return httpx.Response(200, json={"data": [{"id": 7, "type": 0, "ep": 1}]})
    capabilities = SimpleNamespace(network=SimpleNamespace(request=request),
                                   preferences=lambda _uid: {"bgm_session": {"cookie": "synthetic-cookie", "ua": "synthetic-agent"}},
                                   catalog_item=lambda _bid: {"bangumi_tv": {"subject": {"id": 42}}})
    runtime = SimpleNamespace(bgm_progress=capabilities, monitor=PoisonMonitor(), legacy=PoisonMonitor())
    service = BgmProgressSync(runtime)
    assert service._subject_id(1) == 42
    identity = service._identity("synthetic-user")
    assert identity is not None and identity["Cookie"] == "synthetic-cookie"
    async def check() -> None:
        assert (await service._episodes_public(42))[0]["id"] == 7
        status, _body = await service._site_request("POST", "/synthetic", identity, data={"interest": "3"}, referer="/subject/42")
        assert status == 200
    asyncio.run(check())
    assert requests[0][2]["timeout"] == 15 and "Cookie" not in requests[0][2]["headers"]
    assert requests[1][2]["headers"]["Cookie"] == "synthetic-cookie"
    assert requests[1][2]["follow_redirects"] is True


def test_bgm_progress_catalog_item_resolves_ab_snapshot_items(tmp_path: Path) -> None:
    """进度里的 bangumi_id 可能是 AB 目录卡 id(<1e9): bgm_progress 的
    catalog_item 必须经 status_item_by_id 双源解析。只接 lookup_virtual_item
    时 AB 卡的观看进度在 _subject_id 静默返回 None, bgm 同步对整个 AB 目录
    永不触发(FX战士久留美 E01/E02 不同步事故的根因)。"""
    from ab_monitor.integrations.legacy import build_runtime
    from test_metadata_callers import config_for

    repository = StateRepository(tmp_path / "state.db")
    repository.initialize()
    repository.save_status(
        {"items": [{"id": 4053, "title": "FX战士久留美", "bangumi_tv": {"subject": {"id": 622288}}}]},
        100.0,
    )
    runtime = build_runtime(config_for(tmp_path), compatibility=False)
    try:
        resolve = runtime.bgm_progress.catalog_item
        ab_item = resolve(4053) or {}
        assert ((ab_item.get("bangumi_tv") or {}).get("subject") or {}).get("id") == 622288
        # 媒体库为空时虚拟 id 不存在, 双源解析应返回 None 而不是异常。
        assert resolve(1_000_000_272) is None
    finally:
        runtime.close()


def test_runtime_injects_role_ports_without_public_job_engine(tmp_path: Path) -> None:
    from dataclasses import replace

    from ab_monitor.config import AppConfig
    from ab_monitor.integrations.legacy import build_runtime
    from ab_monitor.jobs import JobActor, JobSubmission
    from ab_monitor.jobs.ports import JobCapabilities

    config = replace(AppConfig.from_env(), root_dir=tmp_path, state_db=tmp_path / "state.db",
                     upload_dir=tmp_path / "uploads", app_releases_dir=tmp_path / "app-releases",
                     legacy_module=Path(__file__).resolve().parents[1] / "ab_bangumi_monitor.py")
    runtime = build_runtime(config, compatibility=False)
    try:
        assert isinstance(runtime.jobs, JobCapabilities)
        assert not hasattr(runtime.jobs, "claim") and not hasattr(runtime.jobs, "recover_stale")
        with pytest.raises(AttributeError):
            runtime._monitor = PoisonMonitor()
        assert not hasattr(runtime, "_monitor")
        actor = JobActor("synthetic-owner")
        row = runtime.jobs.agent.submission.submit(JobSubmission("agent_search", "test", actor)).job
        assert runtime.jobs.web.queries.list_for_user(actor)["jobs"][0]["id"] == row["id"]
        claim = runtime.jobs.agent.execution.claim(row["id"])
        assert claim.ok and runtime.jobs.agent.execution.complete(row["id"], token=claim.token).ok
        assert runtime.jobs.agent.queries.get(row["id"])["status"] == "succeeded"
    finally:
        runtime.close()


def test_runtime_exposes_no_public_legacy_objects(tmp_path: Path) -> None:
    from dataclasses import replace

    import pytest
    from ab_monitor.config import AppConfig
    from ab_monitor.integrations.legacy import build_runtime

    config = replace(AppConfig.from_env(), root_dir=tmp_path, state_db=tmp_path / "state.db",
                     upload_dir=tmp_path / "uploads", app_releases_dir=tmp_path / "app-releases",
                     legacy_module=Path(__file__).resolve().parents[1] / "ab_bangumi_monitor.py")
    runtime = build_runtime(config, compatibility=False)
    try:
        for name in ("monitor", "legacy", "auth", "settings", "compatibility_server", "compatibility_thread"):
            assert not hasattr(runtime, name), name
            with pytest.raises(AttributeError):
                setattr(runtime, name, PoisonMonitor())
        assert not runtime.compatibility_ready()
    finally:
        runtime.close()


def test_metadata_network_does_not_expose_legacy_settings(tmp_path: Path) -> None:
    from dataclasses import replace

    from ab_monitor.config import AppConfig
    from ab_monitor.integrations.legacy import build_runtime

    config = replace(AppConfig.from_env(), root_dir=tmp_path, state_db=tmp_path / "state.db",
                     upload_dir=tmp_path / "uploads", app_releases_dir=tmp_path / "app-releases",
                     legacy_module=Path(__file__).resolve().parents[1] / "ab_bangumi_monitor.py")
    runtime = build_runtime(config, compatibility=False)
    try:
        network = runtime.tmdb.network
        assert not hasattr(network, "settings")
        assert network.timeout_seconds > 0
        assert set(network.configuration.proxy_config_provider()) >= {"enabled", "host"}
    finally:
        runtime.close()


def test_ai_administration_probes_before_apply_and_returns_no_core(tmp_path: Path, monkeypatch: Any) -> None:
    from dataclasses import replace

    from ab_monitor.config import AppConfig
    from ab_monitor.integrations.legacy import build_runtime

    config = replace(AppConfig.from_env(), root_dir=tmp_path, state_db=tmp_path / "state.db",
                     upload_dir=tmp_path / "uploads", app_releases_dir=tmp_path / "app-releases",
                     legacy_module=Path(__file__).resolve().parents[1] / "ab_bangumi_monitor.py")
    runtime = build_runtime(config, compatibility=False)
    calls = []
    class Client:
        def __init__(self, settings: dict, **kwargs: Any) -> None:
            self.enabled = True
            self.api_key = settings["ai"]["api_key"]
            self.model = settings["ai"]["model"]
            self.base_url = "https://example.invalid/v1"
            self.proxy = None
        def chat_json(self, *args: Any, **kwargs: Any) -> dict:
            calls.append(self.model)
            if self.model == "bad":
                raise RuntimeError("synthetic-token must stay private")
            return {"ok": True}
    from ab_monitor.runtime import factory as composition

    monkeypatch.setattr(composition, "OpenAICompatClient", Client)
    try:
        before = runtime.configuration.private_payload()
        bad = {"enabled": True, "api_key": "synthetic-token", "model": "bad", "base_url": "https://example.invalid/v1"}
        report = runtime.ai_admin.validate_and_apply(bad)
        assert not report["success"] and "synthetic-token" not in json.dumps(report)
        assert runtime.configuration.private_payload() == before
        good = {**bad, "model": "good"}
        report = runtime.ai_admin.validate_and_apply(good)
        assert report["success"] and report["metadata"]["model"] == "good"
        assert runtime.configuration.private_payload()["ai"]["model"] == "good"
        assert calls == ["bad", "good"]
        assert not hasattr(runtime.ai_admin, "client") and not hasattr(runtime.ai_admin, "monitor")
    finally:
        runtime.close()


def test_runtime_cache_blocks_job_store_and_models_hide_legacy_clients(tmp_path: Path) -> None:
    from dataclasses import replace

    import pytest
    from ab_monitor.config import AppConfig
    from ab_monitor.integrations.legacy import build_runtime

    config = replace(AppConfig.from_env(), root_dir=tmp_path, state_db=tmp_path / "state.db",
                     upload_dir=tmp_path / "uploads", app_releases_dir=tmp_path / "app-releases",
                     legacy_module=Path(__file__).resolve().parents[1] / "ab_bangumi_monitor.py")
    runtime = build_runtime(config, compatibility=False)
    try:
        for cache in (runtime.cache, runtime.media_catalog.cache, runtime.tmdb.cache, runtime.episode_queue.cache):
            assert not hasattr(cache, "repository") and not hasattr(cache, "process_lock")
            for operation in (lambda cache=cache: cache.get("background_jobs", "items", 60),
                              lambda cache=cache: cache.get_any("background_jobs", "items"),
                              lambda cache=cache: cache.set("background_jobs", "items", {})):
                with pytest.raises(ValueError, match="task service"):
                    operation()
            cache.set("synthetic_metadata", "key", {"value": 1})
            assert cache.get_any("synthetic_metadata", "key") == {"value": 1}
        for model in (runtime.research.model(), runtime.media_catalog.model()):
            assert not hasattr(model, "opener") and not hasattr(model, "fallback")
            assert not hasattr(model, "api_key")
            assert isinstance(model.available(), bool)
    finally:
        runtime.close()


def test_web_auth_diagnostic_lookup_preserves_current_session_epoch(tmp_path: Path) -> None:
    from dataclasses import replace

    from ab_monitor.config import AppConfig
    from ab_monitor.integrations.legacy import build_runtime

    config = replace(AppConfig.from_env(), root_dir=tmp_path, state_db=tmp_path / "state.db",
                     upload_dir=tmp_path / "uploads", app_releases_dir=tmp_path / "app-releases",
                     legacy_module=Path(__file__).resolve().parents[1] / "ab_bangumi_monitor.py")
    runtime = build_runtime(config, compatibility=False)
    try:
        created = runtime.web_auth.create_first_user("SyntheticUser", "synthetic-password")
        runtime.web_auth.bump_session_epoch(created["id"])
        user = runtime.web_auth.user_by_name("syntheticuser")
        assert user is not None and user["session_epoch"] == 1
        assert runtime.web_auth.verify_session(runtime.web_auth.make_session(user))["id"] == created["id"]
    finally:
        runtime.close()

from __future__ import annotations

import datetime as dt
import json
import subprocess
import sys
from dataclasses import replace
from pathlib import Path

import pytest
from ab_monitor.capabilities.external import external_execution
from ab_monitor.catalog.build import CatalogBuildConfig, CatalogBuildService
from ab_monitor.catalog.scanning import scan_files
from catalog_build_parity_scenarios import cases, make_environment, observations
from runtime_test_support import graph_for


def make_builder(env):
    monitor = env.monitor
    from ab_monitor.uploads.installation import UploadInstallationService
    uploads = UploadInstallationService(cache=monitor.cache, root=lambda: monitor.settings.downloads_host)
    return CatalogBuildService(
        seed=monitor.catalog_seed,
        matching=monitor.catalog_matching,
        projection=monitor.catalog_projection,
        mapping=monitor.episode_mapping,
        config=lambda: CatalogBuildConfig(
            monitor.settings.downloads_host, dict(monitor.settings.path_aliases),
            monitor.settings.fetch_subject_detail, monitor.settings.fetch_episode_detail,
        ),
        qb=lambda: env.providers, fresh_qb=lambda: env.providers,
        metadata=lambda: env.providers, rss=lambda: env.providers,
        scan=scan_files, manual_uploads=uploads.manual_uploads,
        replacement_sources=monitor.replacement_history_sources,
        subtitle_info=monitor.subtitle_info_for,
        settings_payload=monitor.configuration_service.runtime_payload,
        version=env.core.APP_VERSION,
        today_fn=lambda: dt.date(2026, 7, 6),
        timestamp=lambda: '2026-07-06T12:34:56+00:00',
        workers=lambda: 1,
    )


def test_build_replays_twenty_nine_genuine_old_results_and_side_effects(tmp_path: Path) -> None:
    import ab_bangumi_monitor as core

    def factory(env):
        env.core = core
        return make_builder(env).build

    expected = json.loads((Path(__file__).parent / 'fixtures/catalog_build_parity_transcript.json').read_text())
    assert observations(core, tmp_path, factory) == expected


def environment(tmp_path, name='broadcast-grace-and-missing'):
    import ab_bangumi_monitor as core

    env = make_environment(core, next(case for case in cases() if case['name'] == name), tmp_path)
    env.core = core
    return env


def test_build_runs_one_item_in_independent_process_without_old_modules() -> None:
    root = Path(__file__).resolve().parents[1]
    program = '''
import sys
import datetime as dt
from pathlib import Path
from ab_monitor.catalog.build import CatalogBuildConfig, CatalogBuildService
from ab_monitor.catalog.seeds import CatalogSeedService
from ab_monitor.catalog.matching import SubjectMatchingService
from ab_monitor.catalog.projection import CatalogProjectionService
from ab_monitor.catalog.episode_mapping import EpisodeMappingService
class Rows:
    def catalog_rows(self):
        return ([{'id':1,'official_title':'title','season':1}],[],[])
class Overrides:
    def load(self): return {'1':101}
class Providers:
    def torrents(self): return []
    def server_state(self): return {}
    def episode_sources(self,*a,**k): return []
    collection_sources=episode_sources
    single_episode_sources=episode_sources
    def subject(self,*a,**k): return {'id':101,'eps':1}
    def episodes(self,*a,**k): return [{'sort':1,'type':0,'airdate':'2026-07-01'}]
providers=Providers()
service=CatalogBuildService(
    seed=CatalogSeedService(Rows(),Overrides()),
    matching=SubjectMatchingService(lambda a,b:providers.subject(a),lambda a,b:{},lambda a,b:{}),
    projection=CatalogProjectionService(today_fn=lambda:dt.date(2026,7,6)),
    mapping=EpisodeMappingService(None,lambda:{'episode_mapping_enabled':False},lambda:None),
    config=lambda:CatalogBuildConfig(Path('/unused'),{},True,True),
    qb=lambda:providers,fresh_qb=lambda:providers,metadata=lambda:providers,rss=lambda:providers,
    scan=lambda *a:{'files':[],'completed_video_count':0,'completed_episode_count':0,'video_count':0},
    manual_uploads=lambda:{},replacement_sources=lambda a:[],subtitle_info=lambda a:{},
    settings_payload=lambda:{},version='test',today_fn=lambda:dt.date(2026,7,6),workers=lambda:2)
result=service.build()
assert result['totals']['missing']==1 and result['items'][0]['episode_statuses'][0]['status']=='missing'
assert 'ab_bangumi_monitor' not in sys.modules
assert 'ab_monitor_legacy_core' not in sys.modules
'''
    subprocess.run([sys.executable, '-c', program], cwd=root,
                   env={'PYTHONPATH': str(root / 'backend')}, capture_output=True, check=True)


@pytest.mark.parametrize('method,case', [
    ('qb_state','broadcast-grace-and-missing'),
    ('qb_files','bundle-file-details'),
    ('rss_episodes','broadcast-grace-and-missing'),
    ('rss_collections','broadcast-grace-and-missing'),
    ('bgm_subject','subject-detail-failure'),
    ('bgm_episodes','broadcast-grace-and-missing'),
    ('rss_single','single-feature-fallback'),
    ('qb_pause','manual-local-satisfies-stale-qb'),
])
@pytest.mark.parametrize('fails', [False, True])
def test_build_revoked_io_never_returns_degraded_success(tmp_path, method, case, fails) -> None:
    env = environment(tmp_path, case)
    service = make_builder(env)
    active = [True]
    original = env.providers.request

    def request(name, *args):
        # A first subject call is matching; test the detail catch specifically.
        if name == method and (method != 'bgm_subject' or env.providers.counts.get(name, 0) == 1):
            active[0] = False
            if fails:
                raise OSError('late provider failure')
        return original(name, *args)

    def check():
        if not active[0]:
            raise InterruptedError('build execution expired')

    env.providers.request = request
    with pytest.raises(InterruptedError), external_execution(check):  # noqa: SIM117 - check failure before scope exit
        with pytest.raises(InterruptedError, match='build execution expired'):
            service.build()
    assert not any(row[0] == 'cache_set' for row in env.trace)
    if method != 'qb_pause':
        assert not any(row[0] == 'qb_pause' for row in env.trace)


def test_build_lease_commit_rejection_prevents_qb_pause(tmp_path) -> None:
    env = environment(tmp_path, 'manual-local-satisfies-stale-qb')

    def reject(callback):
        raise InterruptedError('lease publication refused')

    with external_execution(lambda: None, reject), pytest.raises(InterruptedError, match='lease publication refused'):
        make_builder(env).build()
    assert not any(row[0] == 'qb_pause' for row in env.trace)


def test_snapshot_lease_rejection_reaches_builder_and_prevents_publication(tmp_path) -> None:
    from catalog_snapshot_parity_scenarios import SnapshotStore
    from test_catalog_snapshot_domain import make_service

    env = environment(tmp_path, 'manual-local-satisfies-stale-qb')
    store = SnapshotStore()
    notified = []

    class Lease:
        def checkpoint(self): pass
        def close(self): pass
        def commit(self, callback): raise InterruptedError('successor owns refresh')

    class Coordinator:
        def claim(self, seconds): return Lease()

    builder = make_builder(env)
    snapshot = make_service(store, builder=builder.build, coordinator=Coordinator(), notify=notified.append)
    assert snapshot.begin()
    snapshot._refresh_worker(False)
    assert 'successor owns refresh' in snapshot.last_refresh_error
    assert snapshot.latest_status is None and store.writes == [] and notified == []
    assert not any(row[0] == 'qb_pause' for row in env.trace)


@pytest.mark.parametrize('fails', [False, True])
def test_item_exception_boundary_propagates_revoked_scan(tmp_path, fails) -> None:
    env = environment(tmp_path)
    builder = make_builder(env)
    active = [True]
    scan = builder.scan

    def scan_then_revoke(*args):
        result = scan(*args)
        active[0] = False
        if fails:
            raise OSError('late storage scan failure')
        return result

    def check():
        if not active[0]:
            raise InterruptedError('revoked scan')

    builder.scan = scan_then_revoke
    with pytest.raises(InterruptedError), external_execution(check):  # noqa: SIM117 - assert before scope exit
        with pytest.raises(InterruptedError, match='revoked scan'):
            builder.build()


def test_build_detail_limit_and_context_propagation_in_both_pools(tmp_path) -> None:
    from contextvars import ContextVar
    from threading import Barrier

    env = environment(tmp_path, 'bundle-file-details')
    base = env.case['qb_torrents'][0]
    env.case['qb_torrents'] = [{**base, 'hash': f'{index:040x}', 'dlspeed': index} for index in range(20)]
    # Two actual item workers must both carry the caller's lease/check context.
    rows = env.monitor.catalog_seed.rows.catalog_rows
    env.monitor.catalog_seed.rows.catalog_rows = lambda: ([
        {'id':1,'official_title':'title1','season':1}, {'id':2,'official_title':'title2','season':1},
    ], rows()[1], rows()[2])
    env.monitor.catalog_seed.subject_overrides.load = lambda: {'1':101,'2':101}
    service = make_builder(env)
    service.workers = lambda: 2
    actor = ContextVar('catalog_build_actor')
    actor.set('caller-scope')
    original = env.providers.request
    barrier = Barrier(2)
    checks = []

    def request(name, *args):
        assert actor.get() == 'caller-scope'
        if name == 'rss_episodes':
            barrier.wait(timeout=2)
        return original(name, *args)

    def check():
        assert actor.get() == 'caller-scope'
        checks.append(actor.get())

    env.providers.request = request
    with external_execution(check):
        result = service.build()
    assert len(result['items']) == 2 and result['errors'] == []
    requests = [row[1] for row in env.trace if row[0] == 'qb_files']
    assert len(requests) == len(set(requests)) == 16
    assert set(requests) == {f'{index:040x}' for index in range(4,20)}
    assert len(checks) > 50


def test_runtime_build_and_snapshot_use_one_new_owner_after_refresh(tmp_path, monkeypatch) -> None:
    from ab_monitor.integrations.legacy import build_runtime
    from test_metadata_callers import config_for

    runtime = build_runtime(config_for(tmp_path), compatibility=False)
    try:
        service = runtime.catalog_builder
        assert service is graph_for(runtime).catalog_builder
        runtime.refresh_clients()
        assert service is runtime.catalog_builder is graph_for(runtime).catalog_builder
        sentinel = {'items': [], 'totals': {'items': 0}, 'settings': {}}
        observed = []

        def build(force_refresh=False):
            observed.append(force_refresh)
            return sentinel

        monkeypatch.setattr(service, 'build', build)
        assert runtime.catalog_builder.build(force_refresh=True) is sentinel
        # The modern snapshot invokes the new owner, without the legacy facade.
        assert not hasattr(runtime, '_monitor')
        assert runtime.catalog_snapshot.builder(False) is sentinel
        assert observed == [True, False]
    finally:
        runtime.close()


def test_runtime_actual_build_observes_replaced_clients_and_detail_flags(tmp_path, monkeypatch) -> None:

    from ab_monitor.integrations.legacy import build_runtime
    from catalog_build_parity_scenarios import BuildProviders
    from test_metadata_callers import config_for

    runtime = build_runtime(config_for(tmp_path), compatibility=False)
    try:
        service = runtime.catalog_builder
        rows = [{'id':1,'official_title':'title','season':1}]
        monkeypatch.setattr(service.seed, 'load_ab', lambda: (rows, [], []))
        monkeypatch.setattr(service.seed, 'overrides', lambda: {'1':101})
        first = BuildProviders({'bgm_subject':{'id':101,'eps':1},'bgm_episodes':[
            {'sort':1,'type':0,'airdate':'2020-01-01'}]}, [])
        monitor = graph_for(runtime)
        monitor.clients = replace(monitor.clients, qb=first, rss=first, metadata=first)
        monitor.settings.fetch_subject_detail = monitor.settings.fetch_episode_detail = True
        result = service.build()
        assert result['totals']['items'] == 1 and result['totals']['missing'] == 1
        assert first.counts['bgm_subject'] == 2 and first.counts['bgm_episodes'] == 1
        runtime.refresh_clients()
        second = BuildProviders({'bgm_subject':{'id':101,'eps':2}, 'bgm_episodes': []}, [])
        monitor.clients = replace(monitor.clients, qb=second, rss=second, metadata=second)
        monitor.settings.fetch_subject_detail = monitor.settings.fetch_episode_detail = False
        result = service.build()
        assert service is runtime.catalog_builder
        assert result['items'][0]['bangumi_tv']['expected_count'] == 2
        # 关闭外部抓取时仍向 metadata 域查询; 由它决定返回缓存还是空列表,
        # 目录构建不能自己跳过缓存。
        assert second.counts['bgm_subject'] == 1 and second.counts['bgm_episodes'] == 1
        assert first.counts['bgm_subject'] == 2
    finally:
        runtime.close()


def test_disabled_external_episode_fetch_still_uses_the_metadata_cache(tmp_path, monkeypatch) -> None:
    """生产未开分集外呼时, 目录仍必须使用 metadata 缓存里的分集, 不能显示 0 集。"""
    from ab_monitor.integrations.legacy import build_runtime
    from catalog_build_parity_scenarios import BuildProviders
    from test_metadata_callers import config_for

    runtime = build_runtime(config_for(tmp_path), compatibility=False)
    try:
        service = runtime.catalog_builder
        monkeypatch.setattr(service.seed, 'load_ab', lambda: ([{'id':1,'official_title':'租借女友 第五季','season':5}], [], []))
        monkeypatch.setattr(service.seed, 'overrides', lambda: {'1':101})
        episodes = [
            {'sort': 49 + index, 'ep': index + 1, 'type': 0, 'airdate': f'2026-04-{10 + index:02d}'}
            for index in range(12)
        ]
        providers = BuildProviders({'bgm_subject': {'id': 101, 'eps': 12}, 'bgm_episodes': episodes}, [])
        monitor = graph_for(runtime)
        monitor.clients = replace(monitor.clients, qb=providers, rss=providers, metadata=providers)
        monitor.settings.fetch_subject_detail = monitor.settings.fetch_episode_detail = False
        result = service.build()
        item = result['items'][0]
        assert providers.counts['bgm_episodes'] == 1
        assert item['bangumi_tv']['main_episode_count'] == 12
        assert item['bangumi_tv']['expected_count'] == 12
        assert len(item['episode_statuses']) == 12
        assert all(row['official_airdate'] for row in item['episode_statuses'])
    finally:
        runtime.close()


def test_runtime_build_keeps_subject_detail_when_episodes_fetch_fails(tmp_path, monkeypatch) -> None:
    """详情拉成功而分集失败时, 回退只应放弃 episodes, 不能把 subject 重置回搜索行。"""

    from ab_monitor.integrations.legacy import build_runtime
    from catalog_build_parity_scenarios import BuildProviders
    from test_metadata_callers import config_for

    runtime = build_runtime(config_for(tmp_path), compatibility=False)
    try:
        service = runtime.catalog_builder
        rows = [{'id':1,'official_title':'title','season':1}]
        monkeypatch.setattr(service.seed, 'load_ab', lambda: (rows, [], []))
        monkeypatch.setattr(service.seed, 'overrides', lambda: {'1':101})
        providers = BuildProviders({'bgm_subject_sequence': [
            {'id':101,'name_cn':'搜索行','eps':2},
            {'id':101,'name_cn':'详情行','eps':2,'rating':{'score':7.5}},
        ], 'bgm_episodes': OSError('controlled episodes')}, [])
        monitor = graph_for(runtime)
        monitor.clients = replace(monitor.clients, qb=providers, rss=providers, metadata=providers)
        monitor.settings.fetch_subject_detail = monitor.settings.fetch_episode_detail = True
        result = service.build()
        item = result['items'][0]
        assert item['bangumi_tv']['subject']['name_cn'] == '详情行'
        assert item['bangumi_tv']['subject']['rating'] == {'score': 7.5}
    finally:
        runtime.close()


def test_build_capture_refuses_facade_and_remote_archive_contains_tool(tmp_path) -> None:
    import importlib.util
    import os
    import tarfile

    root = Path(__file__).resolve().parents[1]
    tool = root / 'tools/catalog_build_parity_capture.py'
    # strangler 阶段 legacy Monitor.build 是转发门面(合法形态): 工具须穿透门面
    # 从 catalog 真身捕获; 拒绝的只剩「真身被掏空标记」的假实现。
    result = subprocess.run(
        [sys.executable,str(tool),'--source-root',str(root),'--output',str(tmp_path/'captured.json')],
        cwd=root, env=dict(os.environ, PYTHONPATH=str(root/'backend')), capture_output=True)
    assert result.returncode == 0 and (tmp_path/'captured.json').exists()
    captured = json.loads((tmp_path/'captured.json').read_text())
    assert isinstance(captured, dict) and len(captured) == 29
    spec = importlib.util.spec_from_file_location('build_archive_runner',root/'tools/run_remote_backend_tests.py')
    runner = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(runner)
    archive = tmp_path/'snapshot.tar.gz'
    runner.build_archive(archive)
    with tarfile.open(archive) as package:
        actual = package.extractfile('tools/catalog_build_parity_capture.py')
        assert actual is not None and actual.read() == tool.read_bytes()


def test_catalog_matches_legacy_and_current_torrent_ids_once(tmp_path):
    import ab_bangumi_monitor as core

    case = next(item for item in cases() if item["name"] == "active-downloading")
    legacy = case["torrents"][0]["qb_hash"]
    v2 = "b" * 64
    case["qb_torrents"][0].update(hash=v2[:40], magnet_uri=f"magnet:?xt=urn:btih:{legacy}&xt=urn:btmh:1220{v2}")
    case["torrents"].append({**case["torrents"][0], "id": 2, "qb_hash": v2[:40]})
    env = make_environment(core, case, tmp_path)
    env.core = core
    [item] = make_builder(env).build()["items"]

    assert item["qb"]["related_count"] == 1
    assert [row["qb"]["hash"] for row in item["torrents"]["rows"]] == [v2[:40]] * 2


def test_catalog_does_not_assign_shared_folder_tasks_to_sibling_subscription(tmp_path):
    import ab_bangumi_monitor as core

    case = next(item for item in cases() if item["name"] == "active-downloading")
    case["bangumi"] = [
        {"id": identifier, "official_title": f"Show {identifier}", "season": 1, "save_path": "/downloads/title"}
        for identifier in (1, 2)
    ]
    own = case["qb_torrents"][0]
    case["qb_torrents"].append({**own, "hash": "c" * 40, "content_path": "/downloads/title/unassigned.mkv"})
    env = make_environment(core, case, tmp_path)
    env.core = core
    items = {item["id"]: item for item in make_builder(env).build()["items"]}

    assert items[1]["qb"]["related_count"] == 1
    assert items[2]["qb"]["related_count"] == 0


def test_catalog_matches_a_historical_hash_without_a_hash_in_the_url(tmp_path):
    import ab_bangumi_monitor as core

    case = next(item for item in cases() if item["name"] == "active-downloading")
    row = case["torrents"][0]
    row.update(hash=row.pop("qb_hash"), url="https://torrents.example/release.torrent")
    env = make_environment(core, case, tmp_path)
    env.core = core
    [item] = make_builder(env).build()["items"]

    assert item["torrents"]["rows"][0]["qb"]["hash"] == row["hash"]


@pytest.mark.parametrize("directory", ["/downloads/other", "/downloads/title "])
def test_catalog_does_not_attach_qb_task_saved_in_another_directory(tmp_path, directory):
    import ab_bangumi_monitor as core

    case = next(item for item in cases() if item["name"] == "active-downloading")
    case["qb_torrents"][0].update(save_path=directory, content_path=f"{directory}/01.mkv")
    env = make_environment(core, case, tmp_path)
    env.core = core
    [item] = make_builder(env).build()["items"]

    assert item["qb"]["related_count"] == 0
    assert item["torrents"]["rows"][0]["qb"] is None


def test_shared_subscription_folder_yields_only_its_own_playback_video(tmp_path):
    from ab_monitor.playback.sources import PlaybackSourcesService

    import ab_bangumi_monitor as core

    case = next(item for item in cases() if item["name"] == "active-downloading")
    case["bangumi"] = [
        {"id": number, "official_title": f"Show {number}", "season": 1, "save_path": "/downloads/title"}
        for number in (1, 2)
    ]
    first, second = "First - 01.mkv", "Second - 01.mkv"
    case["files"] = [(first, 3_000_000), (second, 3_000_000), ("Unknown - 01.mkv", 3_000_000)]
    task = case["qb_torrents"][0]
    task.update(content_path=f"/downloads/title/{first}", progress=1.0, state="uploading")
    case["qb_torrents"].append({**task, "hash": "b" * 40, "content_path": f"/downloads/title/{second}"})
    case["torrents"].append({**case["torrents"][0], "id": 2, "bangumi_id": 2, "qb_hash": "b" * 40})
    env = make_environment(core, case, tmp_path)
    env.core = core
    items = {item["id"]: item for item in make_builder(env).build()["items"]}
    playback = PlaybackSourcesService(
        configuration=lambda: env.monitor.settings, status=items.get,
        refresh=lambda **_: None, validator=lambda _: False,
    )

    for identifier, filename in [(1, first), (2, second)]:
        item = items[identifier]
        assert item["summary"]["local_completed_video_count"] == 1
        assert [candidate["name"] for candidate in playback.video_candidates_for_item(item, 1)] == [filename]


@pytest.mark.parametrize("release_folder", ["Release/", ""])
@pytest.mark.parametrize("root_alias", [False, True])
def test_completed_single_episode_torrent_cannot_publish_unselected_sibling_video(tmp_path, release_folder, root_alias):
    import ab_bangumi_monitor as core

    case = next(item for item in cases() if item["name"] == "active-downloading")
    wanted = f"{release_folder}Show [01] TV.mkv"
    unwanted = f"{release_folder}Show [01] Uncut.mkv"
    independent = f"{release_folder}Other group [01].mkv"
    hidden = f"{release_folder}.unwanted/Show [01] unfinished.mkv"
    case["files"] = [(name, 3_000_000) for name in (wanted, unwanted, independent, hidden)]
    task = case["qb_torrents"][0]
    task.update(content_path=f"/downloads/title/{release_folder}".rstrip("/"), progress=1.0, state="uploading")
    separate_hash = "e" * 40
    case["qb_torrents"].append({**task, "hash": separate_hash, "content_path": f"/downloads/title/{independent}"})
    case["torrents"].append({**case["torrents"][0], "id": 2, "qb_hash": separate_hash})
    env = make_environment(core, case, tmp_path)
    env.core = core
    builder = make_builder(env)
    if root_alias:
        alias = tmp_path / "download-alias"
        alias.symlink_to(tmp_path / "media", target_is_directory=True)
        env.monitor.settings.downloads_host = alias
    builder.replacement_sources = lambda _ab: [{
        "hash": task["hash"], "episode": 1, "name": "Selected TV", "qb_selected_video_path": wanted,
        "qb_excluded_video_paths": [unwanted],
    }]
    payload = builder.build()
    [item] = payload["items"]
    assert {row["path_relative"] for row in item["local"]["files"] if row["completed"]} == {wanted, independent}
    snapshot, virtual_id = verify_media_index_does_not_restore_download(
        payload, tmp_path, [wanted, unwanted, independent], expected={wanted, independent})
    from ab_monitor.catalog.library_file_visibility import BLOCKED_LIBRARY_VIDEO_KEYS

    assert payload[BLOCKED_LIBRARY_VIDEO_KEYS]
    assert BLOCKED_LIBRARY_VIDEO_KEYS not in snapshot.status_snapshot()
    # The private marker is a dependency even when the provider rows are identical.
    snapshot.latest_status = {key: value for key, value in payload.items() if key != BLOCKED_LIBRARY_VIDEO_KEYS}
    snapshot.latest_status_ts += 1
    refreshed = snapshot.status_item_by_id(virtual_id)
    assert {row["path_relative"] for row in refreshed["local"]["files"]} == {wanted, unwanted, independent}


def verify_media_index_does_not_restore_download(payload, tmp_path, filenames, *, expected):
    from capability_test_support import new_media_test_service
    from test_catalog_item_startup import snapshot_for
    from test_media_library import repository_for

    repository = repository_for(tmp_path)
    root = repository.migrate_legacy_root(str(tmp_path / "media"), "/downloads")
    indexed = repository.upsert_item(root["id"], "title", {"title": "动画"})
    for name in filenames:
        repository.upsert_file(indexed["id"], name, {
            "filename": Path(name).name, "episode": 1, "fingerprint": name, "size": 3_000_000,
            "media_info": {"codec_name": "h264", "duration": 100},
        })
    media = new_media_test_service()
    media.repository = repository
    media._series_review_synced_at = float("inf")
    snapshot = snapshot_for(media)
    snapshot.latest_status = payload
    status = snapshot.status_item_by_id(payload["items"][0]["id"])
    actual = {row["path_relative"] for row in status["local"]["files"] if row["completed"] and row["kind"] == "video"}
    assert actual == expected

    virtual_id = 1_000_000_000 + indexed["id"]
    virtual = snapshot.status_item_by_id(virtual_id)
    actual_virtual = {row["path_relative"] for row in virtual["local"]["files"] if row["completed"]}
    assert actual_virtual == expected
    assert len(repository.files_for_item(indexed["id"])) == len(filenames)
    return snapshot, virtual_id


@pytest.mark.parametrize(("state", "progress"), [("moving", 1.0), ("downloading", 0.5)])
def test_media_index_probe_cannot_mark_a_qb_processing_file_playable(tmp_path, state, progress):
    import ab_bangumi_monitor as core

    case = next(item for item in cases() if item["name"] == "active-downloading")
    filename = "Show [01] processing.mkv"
    case["files"] = [(filename, 3_000_000)]
    task = case["qb_torrents"][0]
    task.update(content_path=f"/downloads/title/{filename}", progress=progress, state=state)
    env = make_environment(core, case, tmp_path)
    env.core = core
    builder = make_builder(env)
    payload = builder.build()
    assert not payload["items"][0]["local"]["files"][0]["completed"]
    snapshot, virtual_id = verify_media_index_does_not_restore_download(payload, tmp_path, [filename], expected=set())
    from ab_monitor.main import create_app
    from fastapi.testclient import TestClient
    from test_metadata_callers import config_for

    with TestClient(create_app(config_for(tmp_path / "web"))) as client:
        assert client.post("/api/auth/setup", json={"username": "owner", "password": "controlled-password"}).status_code == 200
        graph = graph_for(client.app.state.runtime)
        graph.settings.downloads_host = tmp_path / "media"
        graph.playback_sources._status = snapshot.status_item_by_id
        graph.playback_sources._refresh = lambda **_: None
        url = f"/api/video?bangumi_id={virtual_id}&episode=1&file=0"
        headers = {"Range": "bytes=0-3"}
        assert client.get(url, headers=headers).status_code == 404

        task.update(progress=1.0, state="uploading")
        snapshot.latest_status = builder.build()
        snapshot.latest_status_ts += 1
        ready = client.get(url, headers=headers)
        assert (ready.status_code, ready.content) == (206, b"xxxx")


def test_catalog_nested_subscription_keeps_its_files_out_of_the_parent(tmp_path):
    import ab_bangumi_monitor as core

    name = "Child - 01.mkv"
    case = {
        "files": [(f"Season 2/{name}", 3_000_000)],
        "bangumi": [
            {"id": 1, "official_title": "Parent", "season": 1, "save_path": "/downloads/title"},
            {"id": 2, "official_title": "Child", "season": 2, "save_path": "/downloads/title/Season 2"},
        ],
    }
    env = make_environment(core, case, tmp_path)
    env.core = core
    items = {item["id"]: item for item in make_builder(env).build()["items"]}

    assert not items[1]["local"]["files"]
    assert [row["name"] for row in items[2]["local"]["files"]] == [name]


def test_catalog_preserves_owned_upload_after_qb_no_longer_lists_the_task(tmp_path):
    import ab_bangumi_monitor as core

    hash_key = "c" * 40
    filename = "Owned - 01.mkv"
    case = {
        "files": [(filename, 3_000_000), ("Owned - 01.zh.ass", 10), ("Foreign - 01.ass", 10)],
        "bangumi": [
            {"id": number, "official_title": f"Show {number}", "season": 1, "save_path": "/downloads/title"}
            for number in (1, 2)
        ],
        "torrents": [{"id": 1, "bangumi_id": 1, "qb_hash": hash_key}],
    }
    env = make_environment(core, case, tmp_path)
    env.core = core
    builder = make_builder(env)
    builder.manual_uploads = lambda: {
        str(env.monitor.settings.downloads_host / "title" / filename): {"size": 3_000_000, "torrent_hash": hash_key},
    }
    items = {item["id"]: item for item in builder.build()["items"]}

    assert {row["name"] for row in items[1]["local"]["files"]} == {filename, "Owned - 01.zh.ass"}
    assert items[1]["local"]["subtitle_count"] == 1
    assert items[2]["local"]["files"] == []


@pytest.mark.parametrize("folder", ["bundle", " bundle"])
def test_shared_folder_requires_exact_file_evidence_for_completed_bundle(tmp_path, folder):
    import ab_bangumi_monitor as core

    case = next(item for item in cases() if item["name"] == "active-downloading")
    case["bangumi"] = [
        {"id": number, "official_title": f"Show {number}", "season": 1, "save_path": "/downloads/title"}
        for number in (1, 2)
    ]
    case["files"] = [(f"{folder}/Owned - 01.mkv", 3_000_000), ("Other/Owned - 01.mkv", 3_000_000)]
    case["qb_torrents"][0].update(content_path=f"/downloads/title/{folder}", state="uploading", progress=1.0)
    case["qb_files"] = [{"name": f"{folder}/Owned - 01.mkv", "index": 0, "size": 3_000_000, "progress": 1.0}]
    env = make_environment(core, case, tmp_path)
    env.core = core
    items = {item["id"]: item for item in make_builder(env).build()["items"]}

    assert [row["relative"] for row in items[1]["local"]["files"]] == [f"{folder}/Owned - 01.mkv"]
    assert items[2]["local"]["files"] == []


@pytest.mark.parametrize("historical_torrent", [None, "c" * 40])
def test_hashless_upload_uses_selected_episode_and_does_not_follow_replaced_inode(tmp_path, historical_torrent):
    import os

    from ab_monitor.playback.sources import PlaybackSourcesService
    from ab_monitor.uploads.files import file_identity
    from ab_monitor.uploads.ownership import UploadBinding

    import ab_bangumi_monitor as core

    filename = "Upload S02E09.mkv"
    case = {
        "files": [(filename, 100)],
        "bangumi": [
            {"id": number, "official_title": f"Show {number}", "season": 1, "save_path": "/downloads/title"}
            for number in (1, 2)
        ],
    }
    env = make_environment(core, case, tmp_path)
    env.core = core
    builder = make_builder(env)
    media = env.monitor.settings.downloads_host / "title" / filename
    binding = UploadBinding(1, 1.5, "tv").record(file_identity(media))
    builder.manual_uploads = lambda: {str(media): {"size": 100, "binding": binding, "torrent_hash": historical_torrent}}
    items = {item["id"]: item for item in builder.build()["items"]}
    playback = PlaybackSourcesService(
        configuration=lambda: env.monitor.settings, status=items.get, refresh=lambda **_: None, validator=lambda _: False,
    )
    assert [candidate["name"] for candidate in playback.video_candidates_for_item(items[1], 1.5)] == [filename]
    assert not playback.video_candidates_for_item(items[2], 1.5)

    original = media.stat()
    media.rename(media.with_suffix(".old"))
    media.write_bytes(b"y" * 100)
    os.utime(media, ns=(original.st_atime_ns, original.st_mtime_ns))
    assert not playback.video_candidates_for_item(items[1], 1.5)
    stale = {item["id"]: item for item in builder.build()["items"]}
    assert not stale[1]["local"]["files"]
    assert not stale[2]["local"]["files"]

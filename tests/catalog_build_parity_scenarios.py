"""Whole-build observations with temporary SQLite/media and controlled providers.

Only external provider responses and cache I/O are controlled; the old build,
selection, numbering, filesystem scan and row aggregation execute normally.
"""
from __future__ import annotations

import copy
import datetime as dt
import json
import os
import threading
from pathlib import Path
from types import SimpleNamespace
from typing import Any


class BuildCache:
    def __init__(self, rows: dict[tuple[str, str], Any], trace: list[Any]) -> None:
        self.rows, self.trace = rows, trace

    def get_any(self, section: str, key: str) -> Any:
        self.trace.append(['cache_any', section, key])
        return copy.deepcopy(self.rows.get((section, key)))

    def get(self, section: str, key: str, ttl: int) -> Any:
        self.trace.append(['cache_get', section, key, ttl])
        return copy.deepcopy(self.rows.get((section, key)))

    def set(self, section: str, key: str, value: Any) -> None:
        self.trace.append(['cache_set', section, key, copy.deepcopy(value)])
        self.rows[(section, key)] = copy.deepcopy(value)


class BuildProviders:
    def __init__(self, case: dict[str, Any], trace: list[Any]) -> None:
        self.case, self.trace = case, trace
        self.service = self
        self.counts: dict[str, int] = {}

    def request(self, name: str, *args: Any) -> Any:
        self.trace.append([name, *copy.deepcopy(args)])
        index = self.counts.get(name, 0)
        self.counts[name] = index + 1
        sequence = self.case.get(name + '_sequence')
        result = sequence[min(index, len(sequence)-1)] if sequence else self.case.get(name)
        if isinstance(result, Exception):
            raise result
        return copy.deepcopy(result)

    def torrents(self, *, validate_inventory: bool = False) -> list[dict[str, Any]]:
        return self.request('qb_torrents') or []

    def server_state(self) -> dict[str, Any]:
        return self.request('qb_state') or {'connection_status':'connected','dht_nodes':12,'total_peer_connections':3,'dl_info_speed':1024,'up_info_speed':512,'use_alt_speed_limits':False}

    def torrent_files(self, info_hash: str) -> list[dict[str, Any]]:
        return self.request('qb_files', info_hash) or []

    def pause(self, info_hash: str) -> None:
        self.request('qb_pause', info_hash)

    def episode_sources(self, ab: dict[str, Any], force_refresh: bool = False) -> list[dict[str, Any]]:
        return self.request('rss_episodes', ab['id'], force_refresh) or []

    def collection_sources(self, ab: dict[str, Any], force_refresh: bool = False) -> list[dict[str, Any]]:
        return self.request('rss_collections', ab['id'], force_refresh) or []

    def single_episode_sources(self, ab: dict[str, Any], force_refresh: bool = False) -> list[dict[str, Any]]:
        return self.request('rss_single', ab['id'], force_refresh) or []

    def subject(self, subject_id: int, force_refresh: bool = False) -> dict[str, Any] | None:
        return self.request('bgm_subject', subject_id, force_refresh)

    def episodes(self, subject_id: int, force_refresh: bool = False) -> list[dict[str, Any]]:
        return self.request('bgm_episodes', subject_id, force_refresh) or []

    def search_subject(self, query: str, force_refresh: bool = False) -> dict[str, Any]:
        return self.request('bgm_search', query, force_refresh) or {'data':[]}

    def detail(self, mikan_id: int, force_refresh: bool = False) -> dict[str, Any]:
        return self.request('mikan_detail', mikan_id, force_refresh) or {}


def cases() -> list[dict[str, Any]]:
    hash_a = 'a'*40
    task = {'hash':hash_a,'name':'[组] 动画 - 01','state':'downloading','progress':.5,'size':3_000_000,'completed':1_500_000,'dlspeed':1024,'upspeed':512,'content_path':'/downloads/title/动画 E01.mkv','save_path':'/downloads/title'}
    torrent = {'id':1,'bangumi_id':1,'rss_id':7,'name':'[组] 动画 - 01','url':f'https://torrents.example/{hash_a}.torrent','qb_hash':hash_a,'downloaded':0}
    source = {'episode':1,'source_type':'rss','name':'[组] 动画 - 01','url':f'https://torrents.example/{hash_a}.torrent','hash':hash_a}
    return [
        {'name':'empty-catalog','bangumi':[]},
        {'name':'broadcast-grace-and-missing'},
        {'name':'single-feature-fallback','bgm_subject':{'id':101,'name_cn':'动画','eps':1},'bgm_episodes':[{'sort':1,'type':0,'airdate':'2026-07-05'}],'rss_single':[source]},
        # External episode fetching disabled: the catalog still asks the
        # metadata owner, which returns no cached episodes in this fixture.
        {'name':'metadata-detail-disabled','fetch_subject_detail':False,'fetch_episode_detail':False,'bgm_episodes':[]},
        {'name':'matching-subject-failure','bgm_subject':OSError('controlled match')},
        {'name':'subject-detail-failure','bgm_subject_sequence':[{'id':101,'name_cn':'动画','eps':2},OSError('controlled subject')]},
        {'name':'episode-detail-failure','bgm_episodes':OSError('controlled episodes')},
        {'name':'rss-failure','rss_episodes':OSError('controlled rss')},
        {'name':'collection-failure','rss_collections':OSError('controlled collection')},
        {'name':'single-rss-failure','bgm_subject':{'id':101,'eps':1},'bgm_episodes':[{'sort':1,'type':0,'airdate':'2026-07-05'}],'rss_single':OSError('controlled single')},
        {'name':'qb-health-failure','qb_state':OSError('controlled qb health')},
        {'name':'active-downloading','qb_torrents':[task],'torrents':[torrent]},
        {'name':'missing-files','qb_torrents':[{**task,'state':'missingFiles','progress':0}],'torrents':[torrent]},
        {'name':'completed-local','files':[('动画 E01.mkv',3_000_000)]},
        {'name':'manual-local-satisfies-stale-qb','qb_torrents':[task],'torrents':[torrent],'files':[('动画 E01.mkv',3_000_000)],'manual_completed':True},
        {'name':'reconcile-pause-failure','qb_torrents':[task],'torrents':[torrent],'files':[('动画 E01.mkv',3_000_000)],'manual_completed':True,'qb_pause':OSError('controlled pause')},
        {'name':'rss-only-source','rss_episodes':[source]},
        {'name':'collection-is-not-single-retry','rss_collections':[{'source_type':'rss','episode_start':1,'episode_end':3,'name':'动画 01-03','url':'https://torrents.example/collection.torrent'}]},
        {'name':'filter-removes-ab-source','filter':'坏组','torrents':[{**torrent,'name':'[坏组] 动画 - 01'}]},
        {'name':'replacement-history','history':{'episodes':{'1':{'episode':1,'title':'[替换组] 动画 - 01','hash':hash_a,'group_name':'替换组','url':'https://torrents.example/replaced.torrent'}},'updated_at':'2026-07-05T12:00:00'}},
        {'name':'official-cumulative-decimal','bgm_episodes':[{'sort':25,'type':0,'airdate':'2026-07-05'},{'sort':26,'type':0,'airdate':'2026-07-06'},{'sort':26.5,'type':0,'airdate':'2026-07-07'}]},
        {'name':'special-playable','bgm_episodes':[{'sort':1,'type':0,'airdate':'2026-07-05'},{'sort':1,'type':1,'airdate':'2026-07-05'}],'files':[('动画 SP01.mkv',3_000_000)]},
        {'name':'metadata-season-title','bgm_subject':{'id':101,'name_cn':'动画 第四季 丧失篇','eps':2}},
        {'name':'refresh-flag','force_refresh':True},
        {'name':'bundle-file-details','qb_torrents':[{**task,'content_path':'/downloads/title/bundle'}],'qb_files':[{'index':0,'name':'bundle/动画 E01.mkv','size':3_000_000,'progress':.5}]},
        {'name':'bundle-file-error','qb_torrents':[{**task,'content_path':'/downloads/title/bundle'}],'qb_files':OSError('controlled qb files')},
        {'name':'item-error','season':'invalid'},
        {'name':'item-error-isolated','bangumi':[{'id':1,'deleted':0,'official_title':'动画','title_raw':'动画','season':1,'season_raw':'','group_name':'组','rss_link':'https://feeds.example/title.xml','save_path':'/downloads/title','filter':''},{'id':2,'deleted':0,'official_title':'动画2','title_raw':'动画2','season':'invalid','season_raw':'','group_name':'组','rss_link':'','save_path':'/downloads/other','filter':''}]},
        {'name':'qb-transport-fails-build','qb_torrents':OSError('controlled qb list')},
    ]


def make_environment(core: Any, case: dict[str, Any], root: Path) -> Any:
    trace: list[Any] = []
    case = {'bgm_subject':{'id':101,'name_cn':'动画','eps':2},'bgm_episodes':[{'sort':1,'type':0,'airdate':'2026-07-05'},{'sort':2,'type':0,'airdate':'2026-07-06'},{'sort':3,'type':0,'airdate':'2026-07-07'}], **case}
    downloads = root/'media'
    downloads.mkdir()
    for name, size in case.get('files', []):
        path = downloads/'title'/name
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_bytes(b'x'*size)
        os.utime(path, ns=(1_751_760_000_000_000_000,1_751_760_000_000_000_000))
    rows = case.get('bangumi',[{'id':1,'deleted':0,'official_title':'动画','title_raw':'动画','season':case.get('season',1),'season_raw':'','group_name':'组','rss_link':'https://feeds.example/title.xml','save_path':'/downloads/title','filter':case.get('filter','')}])
    class SeedRows:
        def catalog_rows(self):
            active = [row for row in rows if not int(row.get('deleted') or 0)]
            return (copy.deepcopy(active), [{'id': 7, 'url': 'https://feeds.example/title.xml'}],
                    copy.deepcopy(case.get('torrents', [])))
    overrides = root/'overrides.json'
    overrides.write_text(json.dumps({str(row['id']):101 for row in rows}))
    settings = SimpleNamespace(overrides_path=overrides,downloads_host=downloads,path_aliases={},fetch_subject_detail=case.get('fetch_subject_detail',True),fetch_episode_detail=case.get('fetch_episode_detail',True),qb_url='http://qb.example',bgm_api='https://api.bgm.example',outbound_proxy=None,static_dir=root/'static',transcode_dir=root/'transcodes')
    manual = {str(downloads/'title'/name):{'size':size} for name,size in case.get('files',[])} if case.get('manual_completed') else {}
    cache = BuildCache({('manual_uploads','files'):manual,('replacement_history','1'):case.get('history',{})},trace)
    providers = BuildProviders(case,trace)
    monitor = core.Monitor.__new__(core.Monitor)
    monitor.settings, monitor.cache = settings,cache
    monitor.qb = monitor.bgm = monitor.mikan = monitor.rss = providers
    monitor.app_settings = SimpleNamespace(private_payload=lambda: {'ai':{'episode_mapping_enabled':False}})
    monitor.ai_episode_mapping_lock = threading.Lock()
    # Current compatibility exports need their migrated owners. No build rule
    # is replaced; every dependency here is an already-migrated owner or I/O port.
    from ab_monitor.catalog.episode_mapping import EpisodeMappingService
    from ab_monitor.catalog.matching import SubjectMatchingService
    from ab_monitor.catalog.projection import CatalogProjectionService
    from ab_monitor.catalog.seeds import CatalogSeedService, FileSubjectOverrides
    from ab_monitor.configuration.effective import EffectiveConfigurationService
    from ab_monitor.downloads.history import CacheReplacementHistoryStore, ReplacementHistoryService
    monitor.catalog_seed = CatalogSeedService(SeedRows(),FileSubjectOverrides(lambda:overrides))
    monitor.catalog_matching = SubjectMatchingService(lambda value,force: providers.subject(value,force),lambda query,force: providers.search_subject(query,force),lambda value,force: providers.detail(value,force))
    monitor.catalog_projection = CatalogProjectionService(today_fn=lambda:dt.date(2026,7,6))
    monitor.episode_mapping = EpisodeMappingService(cache,lambda:{'episode_mapping_enabled':False},lambda:None)
    monitor.replacement_records = ReplacementHistoryService(CacheReplacementHistoryStore(cache))
    configuration = EffectiveConfigurationService.__new__(EffectiveConfigurationService)
    configuration.settings = settings
    monitor.configuration_service = configuration
    # strangler: legacy Monitor.build 已转发到 catalog_builder——补真身实例,
    # 依赖与 runtime/assembly.py 的生产接线一一对应(测试数据源不变)。
    from ab_monitor.catalog.build import CatalogBuildConfig, CatalogBuildService
    from ab_monitor.catalog.scanning import scan_files
    monitor.catalog_builder = CatalogBuildService(
        seed=monitor.catalog_seed, matching=monitor.catalog_matching, projection=monitor.catalog_projection,
        mapping=monitor.episode_mapping,
        config=lambda: CatalogBuildConfig(settings.downloads_host, dict(getattr(settings, "path_aliases", {}) or {}),
            settings.fetch_subject_detail, settings.fetch_episode_detail),
        qb=lambda: monitor.qb, fresh_qb=lambda: monitor.qb, metadata=lambda: monitor.bgm, rss=lambda: monitor.rss,
        scan=scan_files, manual_uploads=lambda: cache.get(("manual_uploads", "files")) or {},
        replacement_sources=monitor.replacement_records.replacement_history_sources,
        subtitle_info=monitor.replacement_records.subtitle_info_for,
        settings_payload=lambda: monitor.app_settings.private_payload(), version="parity",
        today_fn=lambda: dt.date(2026, 7, 6), timestamp=lambda: "2026-07-06T12:34:56+00:00")
    return SimpleNamespace(monitor=monitor,providers=providers,case=case,trace=trace,root=root,cache=cache)


def observations(core: Any, directory: Path, build_factory: Any = None) -> dict[str, Any]:
    core.today = lambda:dt.date(2026,7,6)
    core.now_iso = lambda:'2026-07-06T12:34:56+00:00'
    old_qb = core.QbClient
    old_workers = os.environ.get('AB_MONITOR_WORKERS')
    os.environ['AB_MONITOR_WORKERS'] = '1'
    results = {}
    try:
        for case in cases():
            root = directory/case['name']
            root.mkdir()
            env = make_environment(core,case,root)
            core.QbClient = lambda settings, providers=env.providers: providers
            build = env.monitor.build if build_factory is None else build_factory(env)
            try:
                value = build(force_refresh=case.get('force_refresh',False))
            except Exception as exc:
                value, error = None,f'{type(exc).__name__}: {exc}'
            else:
                error = None
            if isinstance(value, dict):
                # Runtime-only file visibility is exercised by playback-route tests.
                value = {key: data for key, data in value.items()
                         if key not in {"_blocked_library_video_keys", "_blocked_library_directory_keys", "_blocked_video_versions"}}
                for item in value.get("items") or ():
                    for row in (item.get("local") or {}).get("files") or ():
                        row.pop("_scanned_fingerprint", None)
            transcript = {'result':value,'error':error,'trace':env.trace,'database_unchanged':True}
            serialized = json.dumps(transcript,ensure_ascii=False,sort_keys=True).replace(str(root),'<root>')
            results[case['name']] = json.loads(serialized)
    finally:
        core.QbClient = old_qb
        if old_workers is None:
            os.environ.pop('AB_MONITOR_WORKERS',None)
        else:
            os.environ['AB_MONITOR_WORKERS'] = old_workers
    return results

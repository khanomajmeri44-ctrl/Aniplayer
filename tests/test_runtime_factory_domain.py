"""Whole-runtime independence: fixed owners must assemble without the old core."""
from __future__ import annotations

import os
import subprocess
import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]


def test_runtime_factory_builds_and_closes_when_old_imports_are_blocked(tmp_path):
    program = '''
import importlib.abc, sys
from dataclasses import replace
from pathlib import Path
class RejectOldCore(importlib.abc.MetaPathFinder):
    def find_spec(self, fullname, *args):
        if fullname in {'ab_bangumi_monitor', 'ab_monitor_legacy_core'}:
            raise AssertionError('old core import attempted: ' + fullname)
sys.meta_path.insert(0, RejectOldCore())
from ab_monitor.config import AppConfig
from ab_monitor.runtime.factory import build_runtime
root = Path(sys.argv[1])
config = replace(AppConfig.from_env(), root_dir=root, state_db=root/'state.db',
                 legacy_module=root/'absent-legacy-core.py', upload_dir=root/'uploads',
                 app_releases_dir=root/'app-releases')
runtime = build_runtime(config, compatibility=False, recover_jobs=True)
try:
    from ab_monitor.catalog.scanning import scan_files
    assert runtime.catalog_builder.scan is scan_files
    assert runtime.web_auth.has_users() is False
    runtime.cache.set('runtime-independent-proof', 'key', {'ok': True})
    assert runtime.cache.get('runtime-independent-proof', 'key', 60) == {'ok': True}
    runtime.refresh_clients()
    assert runtime.catalog_builder.scan is scan_files
    assert not {'ab_bangumi_monitor', 'ab_monitor_legacy_core'} & sys.modules.keys()
finally:
    runtime.close()
assert not {'ab_bangumi_monitor', 'ab_monitor_legacy_core'} & sys.modules.keys()
'''
    env = os.environ.copy()
    env['PYTHONPATH'] = str(ROOT / 'backend')
    completed = subprocess.run([sys.executable, '-c', program, str(tmp_path)],
                               cwd=ROOT, env=env, capture_output=True, text=True)
    assert completed.returncode == 0, completed.stderr


def test_actual_worker_uses_independent_factory(tmp_path):
    program = '''
import importlib.abc, sys
from dataclasses import replace
from pathlib import Path
class RejectOldCore(importlib.abc.MetaPathFinder):
    def find_spec(self, fullname, *args):
        if fullname in {'ab_bangumi_monitor', 'ab_monitor_legacy_core'}:
            raise AssertionError('old core import attempted: ' + fullname)
sys.meta_path.insert(0, RejectOldCore())
from ab_monitor.config import AppConfig
from ab_monitor.worker import Worker
root = Path(sys.argv[1])
config = replace(AppConfig.from_env(), root_dir=root, state_db=root/'state.db',
                 legacy_module=root/'absent-legacy-core.py', upload_dir=root/'uploads',
                 app_releases_dir=root/'app-releases')
worker = Worker(config)
try:
    assert worker.runtime.jobs is not None
    assert worker.runtime.job_execution is worker.legacy_execution
    assert worker.job_handlers is not None
    worker.runtime.refresh_clients()
    assert not {'ab_bangumi_monitor', 'ab_monitor_legacy_core'} & sys.modules.keys()
finally:
    worker.runtime.close()
'''
    env = os.environ.copy()
    env['PYTHONPATH'] = str(ROOT / 'backend')
    completed = subprocess.run([sys.executable, '-c', program, str(tmp_path)],
                               cwd=ROOT, env=env, capture_output=True, text=True)
    assert completed.returncode == 0, completed.stderr


def _config(root):
    from dataclasses import replace

    from ab_monitor.config import AppConfig

    return replace(AppConfig.from_env(), root_dir=root, state_db=root / 'state.db',
                   legacy_module=root / 'missing.py', upload_dir=root / 'uploads',
                   app_releases_dir=root / 'app-releases')


def test_refresh_publishes_complete_bundle_and_keeps_dynamic_ports(tmp_path, monkeypatch):
    from dataclasses import replace
    from types import SimpleNamespace

    from ab_monitor.runtime import assembly
    from ab_monitor.runtime.factory import build_runtime

    actual = assembly.build_clients
    bundles = []

    def build(*args):
        bundle = actual(*args)
        generation = len(bundles)
        bundle = replace(bundle, metadata=SimpleNamespace(
            close=bundle.metadata.close,
            subject=lambda *args, **kwargs: {'generation': generation},
            episodes=lambda *args: [{'generation': generation}],
            search_subject=lambda *args, **kwargs: {'generation': generation}),
            qb=SimpleNamespace(torrents=lambda: [{'generation': generation}]))
        bundles.append(bundle)
        return bundle

    monkeypatch.setattr(assembly, 'build_clients', build)
    runtime = build_runtime(_config(tmp_path), compatibility=False)
    try:
        assert runtime.research.metadata.subject(1, False) == {'generation': 0}
        assert runtime.media_catalog.bangumi.subject(1, False) == {'generation': 0}
        assert runtime.web_playback.episodes(1) == [{'generation': 0}]
        assert runtime.credits.bangumi.subject(1, False) == {'generation': 0}
        assert runtime.download_status.torrents() == [{'generation': 0}]
        runtime.refresh_clients()
        assert len(bundles) == 2
        assert runtime.research.metadata.subject(1, False) == {'generation': 1}
        assert runtime.media_catalog.bangumi.subject(1, False) == {'generation': 1}
        assert runtime.web_playback.episodes(1) == [{'generation': 1}]
        assert runtime.credits.bangumi.subject(1, False) == {'generation': 1}
        assert runtime.download_status.torrents() == [{'generation': 1}]

        def fail(*args):
            raise RuntimeError('controlled bundle construction failure')

        monkeypatch.setattr(assembly, 'build_clients', fail)
        import pytest
        with pytest.raises(RuntimeError, match='controlled bundle construction failure'):
            runtime.refresh_clients()
        assert runtime.web_playback.episodes(1) == [{'generation': 1}]
        assert runtime.credits.bangumi.subject(1, False) == {'generation': 1}
        assert runtime.download_status.torrents() == [{'generation': 1}]
    finally:
        runtime.close()


def test_runtime_close_runs_all_cleanup_after_producer_failure(tmp_path, monkeypatch):
    import pytest
    from ab_monitor.catalog.snapshot import CatalogSnapshotService
    from ab_monitor.playback.transcode_clients import TranscodePlaybackService
    from ab_monitor.runtime.factory import build_runtime
    from ab_monitor.subscriptions.browse import SubscriptionBrowseService

    actions = []
    original_browse = SubscriptionBrowseService.close
    original_snapshot = CatalogSnapshotService.close
    original_transcodes = TranscodePlaybackService.close
    original_begin = TranscodePlaybackService.begin_shutdown

    def begin(self):
        actions.append('begin')
        original_begin(self)

    def browse(self):
        actions.append('browse')
        original_browse(self)
        raise RuntimeError('controlled producer failure')

    def snapshot(self):
        actions.append('snapshot')
        original_snapshot(self)

    def transcodes(self):
        actions.append('transcodes')
        original_transcodes(self)

    monkeypatch.setattr(TranscodePlaybackService, 'begin_shutdown', begin)
    monkeypatch.setattr(SubscriptionBrowseService, 'close', browse)
    monkeypatch.setattr(CatalogSnapshotService, 'close', snapshot)
    monkeypatch.setattr(TranscodePlaybackService, 'close', transcodes)
    runtime = build_runtime(_config(tmp_path), compatibility=False)
    with pytest.raises(RuntimeError, match='controlled producer failure'):
        runtime.close()
    assert actions.index('begin') < actions.index('browse') < actions.index('snapshot') < actions.index('transcodes')
    count = len(actions)
    runtime.close()
    assert len(actions) == count


def test_runtime_shutdown_fences_background_metadata_write(tmp_path, monkeypatch):
    import threading
    import time
    from concurrent.futures import ThreadPoolExecutor

    from ab_monitor.runtime import assembly
    from ab_monitor.runtime.factory import build_runtime

    captured = []
    original = assembly.build_clients

    def capture(*args):
        bundle = original(*args)
        captured.append(bundle)
        return bundle

    monkeypatch.setattr(assembly, 'build_clients', capture)
    runtime = build_runtime(_config(tmp_path), compatibility=False)
    service = captured[0].metadata
    entered, release, returned = threading.Event(), threading.Event(), threading.Event()
    def refresh():
        entered.set()
        assert release.wait(5)
        service._cache_value('runtime-shutdown-proof', 'late', {'late': True})
    service._spawn_stale_refresh('shutdown-proof', refresh)
    assert entered.wait(5)
    def close():
        runtime.close()
        returned.set()
    with ThreadPoolExecutor(max_workers=1) as pool:
        future = pool.submit(close)
        time.sleep(0.05)
        try:
            assert not returned.is_set(), 'shutdown must join owned metadata refresh'
        finally:
            release.set()
            future.result(timeout=5)
    assert runtime.cache.get_any('runtime-shutdown-proof', 'late') is None
    assert returned.is_set()
    assert not any(thread.name == 'bgm-swr-shutdown-proof' and thread.is_alive() for thread in threading.enumerate())


def test_factory_cleans_constructed_owners_if_late_initialization_fails(tmp_path, monkeypatch):
    import pytest
    from ab_monitor.catalog.snapshot import CatalogSnapshotService
    from ab_monitor.playback.transcode_clients import TranscodePlaybackService
    from ab_monitor.runtime import factory
    from ab_monitor.subscriptions.browse import SubscriptionBrowseService

    actions = []
    for cls, name in ((CatalogSnapshotService, 'snapshot'), (SubscriptionBrowseService, 'browse'),
                      (TranscodePlaybackService, 'transcodes')):
        original = cls.close
        def close(self, original=original, name=name):
            actions.append(name)
            original(self)
        monkeypatch.setattr(cls, 'close', close)
    def fail(*args, **kwargs):
        raise RuntimeError('controlled late initialization failure')
    monkeypatch.setattr(factory, 'MediaLibraryService', fail)
    with pytest.raises(RuntimeError, match='controlled late initialization failure'):
        factory.build_runtime(_config(tmp_path), compatibility=False)
    assert actions == ['browse', 'snapshot', 'transcodes']

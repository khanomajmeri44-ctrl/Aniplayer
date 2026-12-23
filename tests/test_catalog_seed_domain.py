from __future__ import annotations

from pathlib import Path

import pytest
from runtime_test_support import graph_for


def _seed_store(store) -> None:
    store.upsert_rss({"id": 8, "url": "feed-b"})
    store.upsert_rss({"id": 2, "url": "feed-a"})
    store.upsert_bangumi({"id": 9, "deleted": 0, "title": "星の旅", "extension": "unknown", "rss_link": "feed-b"})
    store.upsert_bangumi({"id": 1, "deleted": None, "title": "第一话", "extension": "retained", "rss_link": "feed-a"})
    store.upsert_bangumi({"id": 4, "deleted": 1, "title": "deleted", "extension": "hidden", "rss_link": "feed-a"})
    store.upsert_torrent({"id": 10, "bangumi_id": 9, "rss_id": 8, "extension": "later"})
    store.upsert_torrent({"id": 5, "bangumi_id": 1, "rss_id": 2, "extension": "earlier"})


def test_catalog_seed_reads_owned_store_rows_and_overrides(tmp_path: Path) -> None:
    from ab_monitor.catalog.seeds import CatalogSeedService, FileSubjectOverrides
    from ab_monitor.repositories.state import StateRepository
    from ab_monitor.subscriptions.store import SqliteSubscriptionStore

    repository = StateRepository(tmp_path / "state.db")
    repository.initialize()
    try:
        store = SqliteSubscriptionStore(repository)
        _seed_store(store)
        mapping = tmp_path / "mapping.json"
        mapping.write_text('{"1":101,"extension":{"unknown":true}}')
        service = CatalogSeedService(store, FileSubjectOverrides(lambda: mapping))
        bangumi, rss, torrent = service.load_ab()
        assert (bangumi, rss, torrent) == store.catalog_rows()
        assert [row["id"] for row in bangumi] == [1, 9]
        assert service.overrides() == {"1": 101, "extension": {"unknown": True}}
    finally:
        repository.engine.dispose()


def test_real_runtime_seed_and_consumers_share_the_owned_store(tmp_path: Path, monkeypatch) -> None:
    from ab_monitor.integrations.legacy import build_runtime
    from test_metadata_callers import config_for

    runtime = build_runtime(config_for(tmp_path), compatibility=False)
    try:
        store = runtime.subscription_store
        _seed_store(store)
        mapping = tmp_path / "mapping.json"
        mapping.write_text('{"1":101}')
        graph_for(runtime).settings.overrides_path = mapping
        service = runtime.catalog_seed
        assert service.load_ab() == store.catalog_rows()
        assert not hasattr(runtime, "_monitor")
        assert runtime.subscription_selection.existing_rss_by_url()["feed-a"]["id"] == 2
        assert runtime.download_service.ab_bangumi_row(1)["extension"] == "retained"
        assert runtime.download_service.torrent_context(5)[1]["id"] == 1
        changed = service.overrides()
        changed["1"] = 999
        assert service.overrides()["1"] == 101
        assert runtime.subscription_selection.existing_mikan_subscriptions(7) == []
    finally:
        runtime.close()


def test_failed_override_port_still_checks_execution_authority() -> None:
    from ab_monitor.capabilities.external import external_execution
    from ab_monitor.catalog.seeds import CatalogSeedService

    current = True
    class Rows:
        def catalog_rows(self):
            return [], [], []
    class Overrides:
        def load(self):
            nonlocal current
            current = False
            raise OSError('fixture storage failed')
    def check():
        if not current:
            raise InterruptedError('fixture expired override reader')
    service = CatalogSeedService(Rows(), Overrides())
    with pytest.raises(InterruptedError, match='expired override reader'), external_execution(check):
        service.overrides()


def test_override_file_interruption_is_propagated_instead_of_empty_mapping(tmp_path: Path, monkeypatch) -> None:
    from ab_monitor.catalog.seeds import load_overrides

    path = tmp_path / 'mapping.json'
    path.write_text('{"1":101}')
    original_open = Path.open
    def open_file(self, *args, **kwargs):
        if self == path:
            raise InterruptedError('fixture interrupted read')
        return original_open(self, *args, **kwargs)
    monkeypatch.setattr(Path, 'open', open_file)
    with pytest.raises(InterruptedError, match='interrupted read'):
        load_overrides(path)


def test_cancelled_override_read_cannot_publish_a_returned_mapping() -> None:
    from ab_monitor.capabilities.external import external_execution
    from ab_monitor.catalog.seeds import CatalogSeedService

    current = True
    class Rows:
        def catalog_rows(self):
            return [], [], []
    class Overrides:
        def load(self):
            nonlocal current
            current = False
            return {'1': 101}
    def check():
        if not current:
            raise InterruptedError('fixture expired reader')
    service = CatalogSeedService(Rows(), Overrides())
    with pytest.raises(InterruptedError, match='expired reader'), external_execution(check):
        service.overrides()


def test_new_seed_service_runs_without_old_modules_in_child(tmp_path: Path) -> None:
    import os
    import subprocess
    import sys

    root = Path(__file__).resolve().parents[1]
    script = '''
import sys
from pathlib import Path
from ab_monitor.catalog.seeds import CatalogSeedService, FileSubjectOverrides
from ab_monitor.repositories.state import StateRepository
from ab_monitor.subscriptions.store import SqliteSubscriptionStore
p=Path(sys.argv[1]); mapping=p/'overrides.json'
repository=StateRepository(p/'state.db'); repository.initialize()
store=SqliteSubscriptionStore(repository)
store.upsert_rss({'id': 2, 'url': 'feed'})
store.upsert_bangumi({'id': 1, 'deleted': None, 'title': 'Show'})
store.upsert_torrent({'id': 5, 'bangumi_id': 1, 'rss_id': 2})
mapping.write_text('{"1":101}')
service=CatalogSeedService(store, FileSubjectOverrides(lambda: mapping))
assert service.load_ab()==store.catalog_rows()
assert service.overrides()=={'1':101}
assert 'ab_bangumi_monitor' not in sys.modules and 'ab_monitor_legacy_core' not in sys.modules
'''
    result = subprocess.run([sys.executable, '-c', script, str(tmp_path)],
                            env=dict(os.environ, PYTHONPATH=str(root / 'backend')), cwd=root,
                            text=True, capture_output=True, timeout=10)
    assert result.returncode == 0, result.stdout + result.stderr

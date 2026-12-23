from __future__ import annotations

from pathlib import Path
from types import SimpleNamespace

from runtime_test_support import graph_for


def test_worker_refresh_reloads_cleared_downloader_overrides(tmp_path: Path, monkeypatch) -> None:
    from ab_monitor.configuration import assembly
    from ab_monitor.configuration.environment import Settings
    from ab_monitor.configuration.sqlite import SqliteSettingsStore
    from ab_monitor.repositories.state import StateRepository

    monkeypatch.setenv("AB_MONITOR_QB_URL", "http://env.fixture:8080")
    monkeypatch.setenv("AB_MONITOR_QB_USERNAME", "env-user")
    monkeypatch.setenv("AB_MONITOR_QB_PASSWORD", "")
    monkeypatch.setenv("AB_MONITOR_DOWNLOADER_PATH", "/env/downloads")
    monkeypatch.setenv("AB_MONITOR_DOWNLOADS_HOST", str(tmp_path / "env"))
    path = tmp_path / "settings.json"
    db = tmp_path / "state.db"
    lock_path = tmp_path / "settings.lock"
    writer_repo = StateRepository(db)
    writer_repo.initialize()
    writer = SqliteSettingsStore(writer_repo, path, lock_path=lock_path)
    reader_repo = StateRepository(db)
    reader = SqliteSettingsStore(reader_repo, path, lock_path=lock_path)
    settings = Settings.from_env()
    rebuilt = []
    service = assembly.file_service(settings, reader, SimpleNamespace(get_any=lambda *args: {}),
                                    lambda: [], lambda: rebuilt.append(settings.qb_url))
    service.refresh_runtime_clients()
    writer.update_from_payload({"services": {
        "qb_url": "http://db.fixture:8080", "qb_username": "db-user", "qb_password": "db-secret",
        "downloader_path": "/db/downloads", "downloads_host": str(tmp_path / "db"),
    }})
    service.refresh_proxy_configuration()
    assert rebuilt == ["http://env.fixture:8080", "http://db.fixture:8080"]
    assert settings.qb_password == "db-secret"

    writer.update_from_payload({"services": {
        "qb_url": "", "qb_username": "", "clear_qb_password": True, "downloader_path": "", "downloads_host": "",
    }})
    service.refresh_proxy_configuration()
    service.refresh_proxy_configuration()
    assert rebuilt == ["http://env.fixture:8080", "http://db.fixture:8080", "http://env.fixture:8080"]
    public = service.service_settings_payload()
    assert public["effective_qb_username"] == "env-user"
    assert public["effective_qb_password_set"] is False
    assert public["effective_downloader_path"] == "/env/downloads"
    assert public["effective_downloads_host"] == str(tmp_path / "env")
    reader_repo.engine.dispose()
    writer_repo.engine.dispose()


def test_effective_configuration_uses_owned_settings_only(tmp_path: Path) -> None:
    from ab_monitor.configuration import assembly, effective
    from ab_monitor.configuration.environment import Settings
    from ab_monitor.configuration.service import AppSettingsStore

    settings = Settings.from_env()
    store = AppSettingsStore(tmp_path / "settings.json")
    store.update_from_payload({"services": {
        "qb_url": "http://qb.fixture:8080/",
        "qb_username": "fixture-user",
        "qb_password": "fixture-password",
        "downloader_path": "/owned/downloads/",
        "downloads_host": str(tmp_path / "media"),
    }})
    service = assembly.file_service(settings, store, SimpleNamespace(get_any=lambda *args: {}), lambda: [], lambda: None)
    assert isinstance(service, effective.EffectiveConfigurationService)
    service.apply_service_settings()
    assert settings.qb_url == "http://qb.fixture:8080"
    assert settings.qb_username == "fixture-user"
    assert settings.qb_password == "fixture-password"
    assert settings.downloader_path == "/owned/downloads"
    assert settings.downloads_host == tmp_path / "media"
    services = service.service_settings_payload()
    assert services["effective_qb_username"] == "fixture-user"
    assert services["effective_qb_password_set"] is True
    assert "effective_ab_url" not in services
    assert "effective_ab_api_token_set" not in services
    assert "ab_config_path" not in services
    runtime = service.runtime_payload()
    assert "ab_db" not in runtime and "ab_url" not in runtime
    assert service.default_downloader_path() == "/owned/downloads"


def test_effective_configuration_is_independent_and_reads_do_not_write(tmp_path: Path) -> None:
    import os
    import subprocess
    import sys

    root = Path(__file__).resolve().parents[1]
    script = '''
import inspect, sys
from pathlib import Path
from types import SimpleNamespace
from ab_monitor.configuration.effective import EffectiveConfigurationService
from ab_monitor.configuration.environment import Settings
assert Path(inspect.getfile(EffectiveConfigurationService)).resolve() == Path(sys.argv[1]).resolve()
settings = Settings.from_env()
class Store:
    def private_payload(self): return {'services': {}}
    def public_payload(self): return {'services': {}, 'subtitles': {}}
    def update_from_payload(self, payload): raise AssertionError('unexpected update')
class Files:
    def journal_counts(self): return (0, 0)
service = EffectiveConfigurationService(settings, Store(), SimpleNamespace(get_any=lambda *args: {}), Files(), lambda: [], lambda: None)
for i in range(100):
    assert service.app_settings_payload()['services']['effective_qb_url']
assert 'ab_bangumi_monitor' not in sys.modules and 'ab_monitor_legacy_core' not in sys.modules
assert 'ab_monitor.integrations.autobangumi' not in sys.modules
'''
    result = subprocess.run([sys.executable, '-c', script, str(root / 'backend/ab_monitor/configuration/effective.py')],
                            env=dict(os.environ, PYTHONPATH=str(root / 'backend')), capture_output=True, text=True, timeout=20)
    assert result.returncode == 0, result.stderr


def test_configuration_refresh_uses_current_client_instance(tmp_path: Path) -> None:
    from ab_monitor.configuration.effective import EffectiveConfigurationService
    from ab_monitor.integrations.legacy import build_runtime
    from test_modern_architecture import config_for

    runtime = build_runtime(config_for(tmp_path), compatibility=False)
    try:
        service = graph_for(runtime).configuration_service
        assert isinstance(service, EffectiveConfigurationService)
        previous = graph_for(runtime).clients.metadata
        runtime.refresh_clients()
        assert graph_for(runtime).clients.metadata is not previous
        assert service is graph_for(runtime).configuration_service
        assert service.app_settings_payload()['services']['effective_downloads_host'] == str(graph_for(runtime).settings.downloads_host)
    finally:
        runtime.close()


def test_legacy_probe_preserves_cancelled_execution_before_any_request(tmp_path: Path, monkeypatch) -> None:
    from types import SimpleNamespace

    import pytest
    from ab_monitor.configuration import assembly

    import ab_bangumi_monitor as core

    opened = []
    def forbidden_open(*args, **kwargs):
        opened.append('request')
        raise AssertionError('cancelled execution issued a request')
    monkeypatch.setattr(assembly, 'build_purpose_opener', lambda *args, **kwargs: SimpleNamespace(open=forbidden_open))
    monitor = core.Monitor.__new__(core.Monitor)
    monitor.settings = core.Settings.from_env()
    monitor.app_settings = core.AppSettingsStore(tmp_path / 'settings.json')
    monitor.cache = SimpleNamespace(get_any=lambda *args: {})
    monitor._build_configuration_service()
    armed = False
    def cancelled():
        if armed:
            raise InterruptedError('fixture cancellation')
    with core._domain_execution_scope(cancelled):
        armed = True
        try:
            with pytest.raises(InterruptedError, match='fixture cancellation'):
                monitor.test_ai_settings_payload({'ai': {'enabled': True, 'api_key': 'fixture-key'}})
        finally:
            armed = False
    assert opened == []

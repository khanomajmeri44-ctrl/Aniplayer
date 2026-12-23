from __future__ import annotations

import json
from pathlib import Path

from runtime_test_support import graph_for


def test_asr_provider_switch_updates_defaults_and_preserves_custom_values(tmp_path: Path) -> None:
    from ab_monitor.aisubs.config import resolve_config
    from ab_monitor.configuration.service import AppSettingsStore

    path = tmp_path / "settings.json"
    store = AppSettingsStore(path)
    saved = store.update_from_payload({"aisubs": {"provider": "elevenlabs"}})["aisubs"]
    assert (saved["base_url"], saved["model"]) == ("https://api.elevenlabs.io/v1", "scribe_v3")
    config = resolve_config(AppSettingsStore(path).private_payload()["aisubs"])
    assert (config.base_url, config.model) == ("https://api.elevenlabs.io/v1", "scribe_v3")

    saved = store.update_from_payload({"aisubs": {
        "provider": "openrouter", "base_url": "https://asr.example/v1", "model": "custom-model",
    }})["aisubs"]
    assert (saved["base_url"], saved["model"]) == ("https://asr.example/v1", "custom-model")
    saved = store.update_from_payload({"aisubs": {"provider": "elevenlabs"}})["aisubs"]
    assert (saved["base_url"], saved["model"]) == ("https://asr.example/v1", "custom-model")
    saved = store.update_from_payload({"aisubs": {"base_url": "", "model": ""}})["aisubs"]
    assert (saved["base_url"], saved["model"]) == ("https://api.elevenlabs.io/v1", "scribe_v3")


def test_asr_reads_legacy_elevenlabs_record_using_openrouter_defaults(tmp_path: Path) -> None:
    from ab_monitor.aisubs.config import resolve_config
    from ab_monitor.configuration.service import AppSettingsStore

    legacy = {
        "provider": "elevenlabs", "base_url": "https://openrouter.ai/api/v1",
        "model": "microsoft/mai-transcribe-2",
    }
    path = tmp_path / "settings.json"
    document = json.dumps({"aisubs": legacy})
    path.write_text(document)
    public = AppSettingsStore(path).public_payload()["aisubs"]
    assert (public["base_url"], public["model"]) == ("https://api.elevenlabs.io/v1", "scribe_v3")
    assert path.read_text() == document
    config = resolve_config(legacy)
    assert (config.base_url, config.model) == ("https://api.elevenlabs.io/v1", "scribe_v3")


def test_configuration_replays_legacy_behavior_with_retired_scheduler_controls(tmp_path: Path) -> None:
    from ab_monitor.configuration import service
    from configuration_parity_scenarios import scenarios

    expected = json.loads((Path(__file__).parent / 'fixtures/configuration_parity_transcript.json').read_text())
    assert scenarios(service, service.AppSettingsStore, tmp_path) == expected


def test_configuration_service_imports_without_loading_old_core(tmp_path: Path) -> None:
    import os
    import subprocess
    import sys

    root = Path(__file__).resolve().parents[1]
    script = '''
import inspect, sys
from pathlib import Path
from ab_monitor.configuration.service import AppSettingsStore
store = AppSettingsStore(Path(sys.argv[1]) / 'settings.json')
store.update_from_payload({'ai': {'api_key': 'fixture-secret'}})
assert store.private_payload()['ai']['api_key'] == 'fixture-secret'
assert 'fixture-secret' not in str(store.public_payload())
assert Path(inspect.getfile(AppSettingsStore)).resolve() == Path(sys.argv[2]).resolve()
assert 'ab_bangumi_monitor' not in sys.modules and 'ab_monitor_legacy_core' not in sys.modules
'''
    result = subprocess.run([sys.executable, '-c', script, str(tmp_path), str(root / 'backend/ab_monitor/configuration/service.py')],
                            env=dict(os.environ, PYTHONPATH=str(root / 'backend')), capture_output=True, text=True, timeout=20)
    assert result.returncode == 0, result.stderr


def sqlite_store(tmp_path: Path):
    from ab_monitor.configuration.sqlite import SqliteSettingsStore
    from ab_monitor.repositories.state import StateRepository

    repository = StateRepository(tmp_path / 'state.db')
    repository.initialize()
    return repository, SqliteSettingsStore(repository, tmp_path / 'settings.json', lock_path=tmp_path / 'settings.lock')


def test_ai_draft_validation_uses_new_rules_without_storage_or_input_mutation(tmp_path: Path, monkeypatch) -> None:
    import copy

    import pytest
    from ab_monitor.configuration.service import AppSettingsStore, build_test_ai_settings

    current = AppSettingsStore(tmp_path / 'settings.json').private_payload()
    current['services']['outbound_proxy_config'].update(enabled=True, host='proxy.example', port=8080)
    before = copy.deepcopy(current)

    def reject_io(*args, **kwargs):
        raise AssertionError('AI draft must not access storage or secrets')

    monkeypatch.setattr(AppSettingsStore, '__init__', reject_io)
    monkeypatch.setattr(AppSettingsStore, 'save', reject_io)
    monkeypatch.setattr(AppSettingsStore, 'public_payload', reject_io)
    request = {'ai': {'providers': [{'id': 'draft', 'base_url': 'https://model.example/v1',
                                   'model': 'draft', 'api_key': 'fixture-secret', 'use_proxy': True}]}}
    drafted = build_test_ai_settings(current, request)
    assert drafted['ai']['providers'][0]['use_proxy'] is True
    assert drafted['ai']['providers'][0]['api_key'] == 'fixture-secret'
    assert current == before
    with pytest.raises(ValueError):
        build_test_ai_settings(current, {'ai': {'providers': [{'base_url': 'file:///fixture', 'model': 'draft'}]}})
    assert current == before
    assert not (tmp_path / 'settings.json').exists()


def test_sqlite_configuration_reads_preserve_historical_keys_without_writes(tmp_path: Path, monkeypatch) -> None:
    repository, first = sqlite_store(tmp_path)
    first.update_from_payload({'ai': {'api_key': 'fixture-key'}, 'services': {'qb_password': 'fixture-password'}})
    first.patch_services({'media_smb_credentials': {'1': {'username': 'fixture-user'}}, 'server_port': '12334'})
    before = repository.load_settings()
    writes = []
    monkeypatch.setattr(repository, 'save_settings', lambda value: writes.append(value))
    for _ in range(100):
        assert first.private_payload()['ai']['api_key'] == 'fixture-key'
        assert first.public_payload()['services']['server_port'] == '12334'
    assert writes == [] and repository.load_settings() == before
    repository.engine.dispose()


def test_retired_ab_settings_never_reach_the_public_payload(tmp_path: Path) -> None:
    repository, store = sqlite_store(tmp_path)
    repository.save_settings({'version': 1, 'services': {
        'ab_url': 'http://ab.fixture:7892', 'ab_api_token': 'fixture-ab-token',
        'subscription_submit_local': True, 'subscription_engine_enabled': True,
        'qb_password': 'fixture-qb-password'}})
    store.refresh()
    assert 'fixture-ab-token' in json.dumps(repository.load_settings())
    public = store.public_payload()
    assert not {'ab_url', 'ab_api_token', 'subscription_submit_local'} & set(public['services'])
    assert public['services']['subscription_engine_enabled'] is True
    assert public['services']['qb_password_set'] is True
    assert 'fixture-ab-token' not in json.dumps(public)
    repository.engine.dispose()


def test_sqlite_configuration_full_update_preserves_concurrent_service_patch(tmp_path: Path) -> None:
    from concurrent.futures import ThreadPoolExecutor
    from threading import Event

    from ab_monitor.configuration.sqlite import SqliteSettingsStore

    repository, first = sqlite_store(tmp_path)
    second = SqliteSettingsStore(repository, tmp_path / 'settings.json', lock_path=tmp_path / 'settings.lock')
    validating, release, attempted, completed = (Event() for _ in range(4))
    validate = first.validate_base_url

    def paused_validate(value):
        validating.set()
        assert release.wait(timeout=5)
        return validate(value)

    first.validate_base_url = paused_validate

    def patch_services():
        attempted.set()
        second.patch_services({'server_port': '12345'})
        completed.set()

    with ThreadPoolExecutor(max_workers=2) as pool:
        update = pool.submit(first.update_from_payload, {'ai': {'base_url': 'https://model.test/v1'}})
        assert validating.wait(timeout=5)
        patch = pool.submit(patch_services)
        assert attempted.wait(timeout=5)
        try:
            assert not completed.wait(timeout=0.1), 'service patch entered before full update released shared DB lock'
        finally:
            release.set()
        update.result(timeout=5)
        patch.result(timeout=5)
    saved = repository.load_settings()
    assert saved['ai']['base_url'] == 'https://model.test/v1'
    assert saved['services']['server_port'] == '12345'
    repository.engine.dispose()


def test_sqlite_push_merge_preserves_other_sections_and_explicit_clear(tmp_path: Path) -> None:
    repository, store = sqlite_store(tmp_path)
    store.patch_push({'xiaomi': {'app_secret': 'fixture-xiaomi'}})
    store.patch_push({'oppo': {'app_key': 'fixture-oppo'}, 'xiaomi': {'app_secret': ''}})
    assert repository.load_settings()['push']['xiaomi']['app_secret'] == 'fixture-xiaomi'
    assert store.patch_push({'xiaomi': {'app_secret': None}}) == {'xiaomi': {}, 'oppo': {'app_key': 'fixture-oppo'}}
    repository.engine.dispose()


def test_invalid_sqlite_update_does_not_change_openlist_secret(tmp_path: Path) -> None:
    import pytest

    repository, store = sqlite_store(tmp_path)
    store.update_from_payload({'services': {'quark_openlist_admin_password': 'fixture-original'}})
    before = repository.load_settings()
    secret = tmp_path / 'secrets/openlist-admin-password'
    with pytest.raises(ValueError, match='TMDB URL'):
        store.update_from_payload({'services': {'quark_openlist_admin_password': 'fixture-rejected'},
                                   'metadata': {'tmdb_base_url': 'https://rejected.test/3'}})
    assert secret.read_text() == 'fixture-original'
    assert repository.load_settings() == before
    assert store.private_payload()['services']['quark_openlist_admin_password_set']
    repository.engine.dispose()


def test_actual_runtime_uses_new_configuration_and_refreshes_clients(tmp_path: Path, monkeypatch) -> None:
    from ab_monitor.configuration.sqlite import SqliteSettingsStore
    from ab_monitor.integrations.legacy import build_runtime
    from test_modern_architecture import config_for

    monkeypatch.setenv('AB_MONITOR_AB_CONFIG', str(tmp_path / 'missing-fixture-config.json'))
    runtime = build_runtime(config_for(tmp_path), compatibility=False)
    try:
        assert isinstance(graph_for(runtime).app_settings, SqliteSettingsStore)
        assert all(cls.__module__ != 'ab_monitor_legacy_core' for cls in type(graph_for(runtime).app_settings).__mro__)
        graph_for(runtime).app_settings.update_from_payload({'ai': {'enabled': True, 'api_key': 'fixture-key',
                                                                 'model': 'fixture-model'}})
        runtime.refresh_clients()
        assert runtime.research.model().model == 'fixture-model'
    finally:
        runtime.close()


def test_sqlite_database_write_failure_restores_credential_file(tmp_path: Path, monkeypatch) -> None:
    import pytest

    repository, store = sqlite_store(tmp_path)
    store.update_from_payload({'services': {'quark_openlist_admin_password': ' fixture-original\n'}})
    before = repository.load_settings()
    secret = tmp_path / 'secrets/openlist-admin-password'
    original = secret.read_bytes()

    def fail_write(value):
        raise OSError('fixture database unavailable')

    monkeypatch.setattr(repository, 'save_settings', fail_write)
    with pytest.raises(OSError, match='database unavailable'):
        store.update_from_payload({'services': {'quark_openlist_admin_password': 'fixture-rejected'}})
    assert secret.read_bytes() == original
    assert secret.stat().st_mode & 0o777 == 0o600
    assert repository.load_settings() == before
    repository.engine.dispose()


def test_sqlite_new_credential_file_removed_when_database_write_fails(tmp_path: Path, monkeypatch) -> None:
    import pytest

    repository, store = sqlite_store(tmp_path)
    before = repository.load_settings()
    secret = tmp_path / 'secrets/openlist-admin-password'

    def fail_write(value):
        raise OSError('fixture database unavailable')

    monkeypatch.setattr(repository, 'save_settings', fail_write)
    with pytest.raises(OSError):
        store.update_from_payload({'services': {'quark_openlist_admin_password': 'fixture-rejected'}})
    assert not secret.exists()
    assert repository.load_settings() == before
    repository.engine.dispose()


def test_cross_process_configuration_changes_preserve_each_other(tmp_path: Path) -> None:
    import os
    import subprocess
    import sys

    repository, _ = sqlite_store(tmp_path)
    root = Path(__file__).resolve().parents[1]
    script = '''
import inspect, sys
from pathlib import Path
from ab_monitor.configuration.sqlite import SqliteSettingsStore
from ab_monitor.repositories.state import StateRepository
folder, index, source = sys.argv[1:]
root = Path(folder)
repository = StateRepository(root / 'state.db')
repository.initialize()
store = SqliteSettingsStore(repository, root / f'config{index}' / 'settings.json', lock_path=root / 'settings.lock')
assert Path(inspect.getfile(type(store))).resolve() == Path(source).resolve()
assert 'ab_monitor_legacy_core' not in sys.modules
sys.stdin.readline()
for number in range(4):
    if index == '0':
        store.update_from_payload({'follow': {'requirements_default': f'fixture-{number}'}})
    else:
        store.patch_services({'server_port': str(12340 + number)})
        store.patch_push({'xiaomi': {'app_secret': f'fixture-secret-{number}'}})
repository.engine.dispose()
'''
    processes = [subprocess.Popen(
        [sys.executable, '-c', script, str(tmp_path), str(index), str(root / 'backend/ab_monitor/configuration/sqlite.py')],
        env=dict(os.environ, PYTHONPATH=str(root / 'backend')), stdin=subprocess.PIPE,
        stdout=subprocess.PIPE, stderr=subprocess.PIPE, text=True) for index in range(2)]
    try:
        for process in processes:
            process.stdin.write('start\n')
            process.stdin.close()
            process.stdin = None
        for process in processes:
            _, stderr = process.communicate(timeout=20)
            assert process.returncode == 0, stderr
        value = repository.load_settings()
        assert value['follow']['requirements_default'] == 'fixture-3'
        assert value['services']['server_port'] == '12343'
        assert value['push']['xiaomi']['app_secret'] == 'fixture-secret-3'
    finally:
        for process in processes:
            if process.poll() is None:
                process.kill()
                process.communicate()
        repository.engine.dispose()


def test_unreadable_existing_credential_prevents_replacement_and_database_write(tmp_path: Path, monkeypatch) -> None:
    import pytest

    repository, store = sqlite_store(tmp_path)
    store.update_from_payload({'services': {'quark_openlist_admin_password': 'fixture-original'}})
    secret = tmp_path / 'secrets/openlist-admin-password'
    original = secret.read_bytes()
    before = repository.load_settings()
    read_text = Path.read_text
    writes = []

    def deny_secret(path, *args, **kwargs):
        if path == secret:
            raise PermissionError('fixture credential unreadable')
        return read_text(path, *args, **kwargs)

    def fail_write(value):
        writes.append(value)
        raise OSError('fixture database unavailable')

    monkeypatch.setattr(Path, 'read_text', deny_secret)
    monkeypatch.setattr(repository, 'save_settings', fail_write)
    with pytest.raises(PermissionError, match='credential unreadable'):
        store.update_from_payload({'services': {'quark_openlist_admin_password': 'fixture-rejected'}})
    assert writes == []
    assert secret.read_bytes() == original
    assert repository.load_settings() == before
    repository.engine.dispose()


def test_agent_file_approval_mode_defaults_manual_and_validates(tmp_path: Path) -> None:
    _repository, store = sqlite_store(tmp_path)
    assert store.private_payload()["ai"]["agent_file_approval_mode"] == "manual"
    assert store.private_payload()["ai"]["agent_download_delete_approval_mode"] == "manual"
    store.update_from_payload({"ai": {"agent_file_approval_mode": "ai"}})
    assert store.private_payload()["ai"]["agent_file_approval_mode"] == "ai"
    store.update_from_payload({"ai": {"agent_download_delete_approval_mode": "ai"}})
    assert store.private_payload()["ai"]["agent_download_delete_approval_mode"] == "ai"
    try:
        store.update_from_payload({"ai": {"agent_file_approval_mode": "sometimes"}})
    except ValueError as exc:
        assert "manual or ai" in str(exc)
    else:
        raise AssertionError("invalid approval mode must be rejected")


def test_agent_auto_scrape_review_roundtrips_and_survives_reload(tmp_path: Path) -> None:
    """dispatch 总开关必须有写路径: 此前只有读路径, 写 false 会被 merge 白名单
    静默丢弃, 开关永远为 True(2026-11-07 刮削审查实锤)。"""
    from ab_monitor.configuration import service

    store = service.AppSettingsStore(tmp_path / "settings.json")
    assert store.private_payload()["services"]["agent_auto_scrape_review"] is True
    store.update_from_payload({"services": {"agent_auto_scrape_review": False}})
    assert store.private_payload()["services"]["agent_auto_scrape_review"] is False
    reloaded = service.AppSettingsStore(tmp_path / "settings.json")
    assert reloaded.private_payload()["services"]["agent_auto_scrape_review"] is False


def test_mcp_servers_patch_services_roundtrips_and_survives_save(tmp_path: Path) -> None:
    """MCP 配置必须走 patch_services 白名单: mcp_servers 键漏登记
    default_data 时 merge 静默丢弃, 管理面板每次保存后读回旧值
    (2026-12-12 联网搜索开关保存即回弹实锤)。存内存视图、落盘、
    重载三处必须同时保留; 未登记键仍须被过滤。"""
    from ab_monitor.integrations.capabilities import LegacyConfigurationAdapter
    from ab_monitor.mcp.manager import McpManager
    from ab_monitor.runtime.ownership import fenced_write

    class _ImmediateExecution:
        def commit(self, operation):
            return operation()

    class _RuntimeStub:
        def __init__(self, configuration):
            self.configuration = configuration

    _repository, store = sqlite_store(tmp_path)
    configuration = LegacyConfigurationAdapter(
        store.private_payload, fenced_write(_ImmediateExecution(), store.patch_services)
    )
    manager = McpManager(_RuntimeStub(configuration))

    # 未登记键仍然被 merge 白名单过滤 (防止遗留垃圾键复活)。
    store.patch_services({"some_unknown_service_key": {"a": 1}})
    assert "some_unknown_service_key" not in store.private_payload()["services"]

    saved = manager.save_glm_web_search({"enabled": True, "region": "cn", "auth_token": "test-coding-plan-key"})
    assert saved["builtin"]["enabled"] is True
    assert manager.list_public_servers()["builtin"]["enabled"] is True

    # 无关设置保存 (storage.write(self.data)) 不得抹掉 MCP 配置。
    store.save()
    assert manager.list_public_servers()["builtin"]["enabled"] is True

    # 关闭后重启进程 (新 store 从盘加载) 仍保持关闭。
    manager.save_glm_web_search({"enabled": False, "region": "cn"})
    _repository2, reloaded = sqlite_store(tmp_path)
    assert reloaded is not store
    manager2 = McpManager(_RuntimeStub(LegacyConfigurationAdapter(
        reloaded.private_payload, fenced_write(_ImmediateExecution(), reloaded.patch_services)
    )))
    assert manager2.list_public_servers()["builtin"]["enabled"] is False

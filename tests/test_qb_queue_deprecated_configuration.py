from copy import deepcopy

from ab_monitor.configuration.service import AppSettingsStore
from test_configuration_domain import sqlite_store

DEPRECATED = ['stalled_download_scheduler_enabled', 'stalled_download_timeout_hours']


def test_historical_true_config_reads_disabled_without_rewriting_storage(tmp_path):
    repository, store = sqlite_store(tmp_path)
    settings = repository.load_settings()
    settings['services'].update(stalled_download_scheduler_enabled=True, stalled_download_timeout_hours=123)
    repository.save_settings(settings)
    before = deepcopy(repository.load_settings())
    assert store.private_payload()['services']['stalled_download_scheduler_enabled'] is False
    assert store.public_payload()['services']['stalled_download_scheduler_enabled'] is False
    assert repository.load_settings() == before
    repository.engine.dispose()


def test_legacy_payload_fields_are_accepted_ignored_and_reported(tmp_path):
    store = AppSettingsStore(tmp_path / 'settings.json')
    before = store.private_payload()['services']['stalled_download_timeout_hours']
    result = store.update_from_payload({'services': {'stalled_download_scheduler_enabled': True,
                                                    'stalled_download_timeout_hours': 'obsolete-invalid'}})
    assert result['deprecated_fields'] == DEPRECATED
    assert result['services']['stalled_download_scheduler_enabled'] is False
    assert result['services']['stalled_download_timeout_hours'] == before
    assert store.private_payload()['services']['stalled_download_scheduler_enabled'] is False


def test_internal_patch_cannot_restore_deprecated_scheduler(tmp_path):
    repository, store = sqlite_store(tmp_path)
    store.patch_services({'stalled_download_scheduler_enabled': True, 'stalled_download_timeout_hours': 100,
                          'server_port': '12345'})
    assert store.private_payload()['services']['stalled_download_scheduler_enabled'] is False
    assert repository.load_settings()['services']['stalled_download_scheduler_enabled'] is False
    assert repository.load_settings()['services']['stalled_download_timeout_hours'] == 6
    assert repository.load_settings()['services']['server_port'] == '12345'
    repository.engine.dispose()

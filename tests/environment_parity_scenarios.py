"""Environment defaults and clamping observed from the original Settings owner."""
from __future__ import annotations

import dataclasses
from pathlib import Path
from unittest.mock import patch


def scenarios(module):
    result = {}
    cases = {
        'defaults': {},
        'valid': {'AB_MONITOR_HOST': 'fixture-host', 'AB_MONITOR_PORT': '12334',
                  'AB_MONITOR_QB_URL': 'http://fixture.test:8080/', 'AB_MONITOR_QB_USERNAME': 'fixture-user',
                  'AB_MONITOR_QB_PASSWORD': 'fixture-password',
                  'AB_MONITOR_BGM_API': 'https://fixture.test/', 'AB_MONITOR_OUTBOUND_PROXY': 'http://ignored.test:3128',
                  'AB_MONITOR_AI_PROXY': 'http://ignored.test:3128'},
        'paths': {name: '/fixture/' + name.lower() for name in (
            'AB_MONITOR_DOWNLOADS_HOST', 'AB_MONITOR_CACHE',
            'AB_MONITOR_STATUS_CACHE', 'AB_MONITOR_OVERRIDES', 'AB_MONITOR_AUTH', 'AB_MONITOR_APP_SETTINGS',
            'AB_MONITOR_STATIC', 'AB_MONITOR_TRANSCODE_DIR')},
        'aliases': {'AB_MONITOR_PATH_ALIASES': '{"/fixture/a":"/fixture/b","number":2}'},
        'aliases-malformed': {'AB_MONITOR_PATH_ALIASES': '{invalid'},
        'aliases-not-object': {'AB_MONITOR_PATH_ALIASES': '[1]'},
        'minimums': {name: '-1' for name in ('AB_MONITOR_PORT', 'AB_MONITOR_TRANSCODE_SEGMENT_SECONDS',
                                           'AB_MONITOR_TRANSCODE_THREADS', 'AB_MONITOR_TRANSCODE_MAX_ACTIVE',
                                           'AB_MONITOR_CACHE_TTL', 'AB_MONITOR_BGM_TIMEOUT', 'AB_MONITOR_UPLOAD_MAX_BYTES')},
        'maximums': {name: '999999999999999' for name in ('AB_MONITOR_PORT', 'AB_MONITOR_TRANSCODE_SEGMENT_SECONDS',
                                                         'AB_MONITOR_TRANSCODE_THREADS', 'AB_MONITOR_TRANSCODE_MAX_ACTIVE',
                                                         'AB_MONITOR_CACHE_TTL', 'AB_MONITOR_BGM_TIMEOUT', 'AB_MONITOR_UPLOAD_MAX_BYTES')},
        'invalid-numbers': {'AB_MONITOR_PORT': 'invalid', 'AB_MONITOR_TRANSCODE_READRATE': 'invalid',
                            'AB_MONITOR_BGM_RETRY_DELAY': 'invalid'},
        'float-minimum': {'AB_MONITOR_TRANSCODE_READRATE': '-1', 'AB_MONITOR_BGM_RETRY_DELAY': '-1'},
        'float-maximum': {'AB_MONITOR_TRANSCODE_READRATE': '99', 'AB_MONITOR_BGM_RETRY_DELAY': '99'},
        'preset-valid': {'AB_MONITOR_TRANSCODE_PRESET': ' VERYFAST '},
        'preset-invalid': {'AB_MONITOR_TRANSCODE_PRESET': 'invalid'},
        'booleans-true': {'AB_MONITOR_TRANSCODE_MULTI_VARIANT': 'TRUE', 'AB_MONITOR_FETCH_SUBJECT_DETAIL': 'true',
                          'AB_MONITOR_FETCH_EPISODE_DETAIL': 'yes'},
        'booleans-case': {'AB_MONITOR_TRANSCODE_MULTI_VARIANT': 'off', 'AB_MONITOR_FETCH_SUBJECT_DETAIL': 'TRUE'},
        'empty-values': {'AB_MONITOR_PORT': '', 'AB_MONITOR_PATH_ALIASES': ''},
    }
    for name, env in cases.items():
        with patch.dict(module.os.environ, env, clear=True):
            value = dataclasses.asdict(module.Settings.from_env())
        result[name] = {key: str(item) if isinstance(item, Path) else item for key, item in value.items()}
    for index, raw in enumerate([None, '', ' 2 ', '-1', 'invalid', '3.5', '9999']):
        env = {} if raw is None else {'FIXTURE_VALUE': raw}
        with patch.dict(module.os.environ, env, clear=True):
            result[f'integer-{index}'] = module.env_int('FIXTURE_VALUE', 4, 1, 10)
            result[f'float-{index}'] = module.env_float('FIXTURE_VALUE', 4.5, 1.0, 10.0)
    return result

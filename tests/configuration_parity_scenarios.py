"""Observable configuration contracts captured from the untouched legacy owner."""
from __future__ import annotations

import copy
import json
from pathlib import Path
from unittest.mock import patch


def scenarios(module, store_type, root: Path):
    result = {}

    def observe(store, path):
        secret = path.parent / 'secrets/openlist-admin-password'
        return {
            'private': store.private_payload(), 'public': store.public_payload(),
            'disk': json.loads(path.read_text()) if path.exists() else None,
            'file_mode': path.stat().st_mode & 0o777 if path.exists() else None,
            'secret': secret.read_text() if secret.exists() else None,
            'secret_mode': secret.stat().st_mode & 0o777 if secret.exists() else None,
        }

    legacy_requirements = module.LEGACY_DEFAULT_FOLLOW_REQUIREMENTS
    previous_requirements = module.PREVIOUS_DEFAULT_FOLLOW_REQUIREMENTS
    seed = {
        'ai': {'api_key': 'fixture-ai-key', 'fallback_enabled': True,
               'fallback_base_url': 'https://backup.test/v1', 'fallback_api_key': 'fixture-backup-key',
               'providers': [{'id': 'one', 'base_url': 'https://model.test/v1', 'model': 'fixture-model',
                              'api_key': 'fixture-provider-key', 'enabled': True}]},
        'subtitles': {'opensubtitles_api_key': 'fixture-subtitle-key'},
        'danmaku': {'app_secret_1': 'fixture-danmaku-one', 'app_secret_2': 'fixture-danmaku-two'},
        'metadata': {'tmdb_bearer_token': 'fixture-tmdb-token'},
        'services': {'qb_password': 'fixture-qb-password',
                     'email_smtp_password': 'fixture-mail-password', 'quark_web_cookie': 'fixture-cookie',
                     'quark_openlist_admin_password': 'fixture-openlist-password',
                     'pikpak_password': 'fixture-pikpak-password', 'pikpak_refresh_token': 'fixture-pikpak-token',
                     'media_smb_credentials': {'2': {'username': 'fixture-user', 'domain': 'fixture-domain'}}},
    }
    operations = {
        'empty-update': {},
        'ai-url-model': {'ai': {'enabled': True, 'base_url': ' https://model.test/v1/ ', 'model': ' model with spaces '}},
        'ai-key-blank-preserve': {'ai': {'api_key': '', 'fallback_api_key': ''}},
        'ai-key-clear': {'ai': {'clear_api_key': True, 'clear_fallback_api_key': True}},
        'fallback': {'ai': {'fallback_enabled': True, 'fallback_base_url': 'https://backup.test/v1/', 'fallback_model': ' backup model '}},
        'providers-preserve': {'ai': {'providers': [{'id': 'one', 'base_url': 'https://model.test/v1', 'model': 'new-model'}]}},
        'providers-clear': {'ai': {'providers': [{'id': 'one', 'base_url': 'https://model.test/v1', 'api_key': ''}]}},
        'providers-generate-id': {'ai': {'providers': [{'base_url': 'https://model.test/v1', 'api_key': 'fixture-new-key'}]}},
        'providers-reorder': {'ai': {'providers': [{'id': 'two', 'base_url': 'https://second.test/v1', 'api_key': 'fixture-two-key'},
                                               {'id': 'one', 'base_url': 'https://model.test/v1'}]}},
        'resource-sites': {'ai': {'resource_sites': ['https://site.test', 'https://site.test/', 'https://search.test/?q={query}']}},
        'follow-custom': {'follow': {'quick_auto_default': False, 'requirements_default': '  1080p\n\x00 custom  '}},
        'follow-legacy': {'follow': {'requirements_default': legacy_requirements}},
        'follow-previous': {'follow': {'requirements_default': previous_requirements}},
        'subtitles-font': {'subtitles': {'opensubtitles_enabled': True, 'font_family': ' foo;{bar}\n', 'opensubtitles_api_key': ''}},
        'subtitles-clear': {'subtitles': {'clear_opensubtitles_api_key': True}},
        'danmaku': {'danmaku': {'enabled': False, 'app_id': 'foo ! bar', 'username': ' user\n', 'version': 'v1!2', 'app_secret_1': ''}},
        'danmaku-clear': {'danmaku': {'clear_app_secret_1': True, 'clear_app_secret_2': True}},
        'service-urls-paths': {'services': {'qb_url': 'http://localhost:8080/',
                                          'downloads_host': '/fixture/media/', 'downloader_path': '/downloads/', 'qb_username': ' user '}},
        'service-blank-credentials': {'services': {'qb_password': '', 'email_smtp_password': ''}},
        'service-clear-credentials': {'services': {'clear_qb_password': True}},
        'smtp': {'services': {'email_smtp_host': ' mail.test ', 'email_smtp_port': 587, 'email_smtp_security': 'STARTTLS',
                             'email_from_name': 'Fixture\n', 'email_smtp_username': ' fixture-user '}},
        'quotas': {'services': {'post_seed_transcode_ratio': 1.23456, 'stalled_download_timeout_hours': 8.12345,
                               'pikpak_stalled_hours': 12.34567, 'pikpak_daily_traffic_gb': 1.2345}},
        'openlist-blank-preserve': {'services': {'quark_openlist_admin_password': ''}},
        'openlist-clear': {'services': {'quark_openlist_clear_admin_password': True}},
        'openlist-replace': {'services': {'quark_openlist_admin_password': 'fixture-replaced-password'}},
        'quark-webdav': {'services': {'quark_enabled': True, 'quark_webdav_base': 'http://localhost:5244/dav',
                                     'quark_webdav_user': 'fixture', 'quark_webdav_password': 'fixture-webdav',
                                     'quark_tv_query_token': 'fixture-query'}},
        'tmdb': {'metadata': {'tmdb_enabled': True, 'tmdb_base_url': 'https://api.themoviedb.org/3/',
                             'default_source_priority': ['tmdb', 'bangumi'], 'tmdb_bearer_token': ''}},
        'tmdb-clear': {'metadata': {'clear_tmdb_bearer_token': True}},
        'unknown-keys': {'ai': {'unknown': 'ignored'}, 'services': {'unknown': 'ignored'}, 'ignored': 1},
    }
    invalid = {
        'ai-url': {'ai': {'base_url': 'file:///fixture'}},
        'model-empty': {'ai': {'model': ''}},
        'key-too-long': {'ai': {'api_key': 'f' * 4097}},
        'fallback-url': {'ai': {'fallback_base_url': 'ftp://fixture.test'}},
        'provider-count': {'ai': {'providers': [{}] * 7}},
        'provider-empty': {'ai': {'providers': []}},
        'provider-url': {'ai': {'providers': [{'base_url': 'file:///fixture'}]}},
        'provider-proxy-without-config': {'ai': {'providers': [{'base_url': 'https://model.test', 'use_proxy': True}]}},
        'provider-proxy-type': {'ai': {'providers': [{'base_url': 'https://model.test', 'use_proxy': 'yes'}]}},
        'resource-http': {'ai': {'resource_sites': ['http://site.test']}},
        'resource-private-ip': {'ai': {'resource_sites': ['https://127.0.0.1/']}},
        'resource-credentials': {'ai': {'resource_sites': ['https://fixture:fixture@site.test/']}},
        'resource-port': {'ai': {'resource_sites': ['https://site.test:444/']}},
        'resource-empty': {'ai': {'resource_sites': []}},
        'prompt-long': {'ai': {'follow_group_prompt': 'f' * 8001}},
        'subtitles-host': {'subtitles': {'opensubtitles_base_url': 'https://other.test/api/v1'}},
        'path-relative': {'services': {'downloads_host': 'relative'}},
        'path-null': {'services': {'downloads_host': '/fixture\x00'}},
        'smtp-port': {'services': {'email_smtp_port': 65536}},
        'smtp-security': {'services': {'email_smtp_security': 'invalid'}},
        'share-ratio': {'services': {'post_seed_transcode_ratio': 0.01}},
        'stalled-limit': {'services': {'stalled_download_timeout_hours': 721}},
        'pikpak-limit': {'services': {'pikpak_daily_traffic_gb': -1}},
        'tmdb-host': {'metadata': {'tmdb_base_url': 'https://other.test/3'}},
        'priority-duplicate': {'metadata': {'default_source_priority': ['bangumi', 'bangumi']}},
    }
    for name, payload in (operations | invalid).items():
        path = root / name / 'settings.json'
        path.parent.mkdir(parents=True)
        path.write_text(json.dumps(copy.deepcopy(seed)))
        # Replay the original fixture mode even when the test runner uses
        # umask 077. A rejected edit must preserve that initial file mode.
        path.chmod(0o644)
        store = store_type(path)
        with patch.object(module.secrets, 'token_hex', return_value='fixture-generated-id'):
            try:
                returned = store.update_from_payload(payload)
                outcome = {'return': returned}
            except ValueError as exc:
                outcome = {'error': str(exc)}
        result[name] = dict(outcome, state=observe(store, path))
    for name, data in {
        'new-defaults': None, 'broken-file': 'broken json',
        'legacy-defaults': {'follow': {'requirements_default': legacy_requirements}, 'ai': {'resource_sites': module.DEFAULT_RESOURCE_SITES_LEGACY}},
        'malformed-sections': {'ai': [], 'services': [], 'subtitles': {'opensubtitles_base_url': 'http://wrong.test'}, 'follow': None},
    }.items():
        path = root / name / 'settings.json'
        path.parent.mkdir(parents=True)
        if data is not None:
            path.write_text(json.dumps(data) if isinstance(data, dict) else data)
            path.chmod(0o644)
        store = store_type(path)
        if name == 'broken-file':
            result[name] = {'private': store.private_payload(), 'public': store.public_payload(), 'disk': path.read_text()}
        else:
            result[name] = observe(store, path)
    return result

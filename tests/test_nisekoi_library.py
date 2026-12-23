from ab_monitor.services.media_library import clean_media_folder_title
from capability_test_support import inject_media_test_ports

import ab_bangumi_monitor as legacy


def test_release_folder_nested_technical_parentheses():
    assert clean_media_folder_title('[Kamigami] Nisekoi [1920×1080 x264 AAC Sub(Cht,Chs,Jap)]') == 'Nisekoi'
    assert clean_media_folder_title('[Example] Another Title [1080p x264 AAC Sub(Chs)]') == 'Another Title'
    assert clean_media_folder_title('[Title]') == 'Title'
    assert clean_media_folder_title('Title (Another Story)') == 'Title (Another Story)'


def test_verified_subject_installments_override_ambiguous_title_and_folder():
    items = [
        {'id': 50, 'title': '伪恋', 'season': 1, 'host_save_path': '/nas/伪恋/Season 1',
         'bangumi_tv': {'subject': {'id': 74628}}, 'summary': {'landed_count': 20, 'expected_count': 20}},
        {'id': 52, 'title': '伪恋：', 'season': 1, 'host_save_path': '/nas/伪恋：/Season 1',
         'bangumi_tv': {'subject': {'id': 114758}}, 'summary': {'landed_count': 0, 'expected_count': 12}},
    ]
    legacy.annotate_series_installments(items)
    assert items[0]['series_key'] == items[1]['series_key']
    assert [item['season'] for item in items] == [1, 2]
    assert [entry['label'] for entry in items[0]['series_entries']] == ['第 1 季', '第 2 季']
    assert items[0]['series_entries'][0]['landed_count'] == 20
    assert items[1]['host_save_path'] == '/nas/伪恋：/Season 1'


def test_title_punctuation_alone_does_not_infer_sequel():
    items = [{'id': 1, 'title': 'Other'}, {'id': 2, 'title': 'Other：'}]
    legacy.annotate_series_installments(items)
    assert all(item['season'] == 1 for item in items)
    assert legacy.provider_installment_identity({
        'installment_kind': 'sp', 'bangumi_tv': {'subject_id': 74628},
    }) == {}


def test_scanned_first_season_enriches_stale_catalog_and_preserves_missing_sequel(tmp_path):
    from types import SimpleNamespace

    from ab_monitor.repositories.media import MediaRepository
    from ab_monitor.repositories.state import StateRepository
    from ab_monitor.services.media_library import MediaLibraryService

    state = StateRepository(tmp_path / 'state.db')
    state.initialize()
    repository = MediaRepository(state)
    root = repository.migrate_legacy_root(str(tmp_path), '/downloads')
    item = repository.upsert_item(root['id'], 'release', {'folder_name': 'release', 'title': 'Nisekoi', 'season': 1})
    repository.apply_item_metadata(item['id'], {'title': '伪恋', 'bangumi_subject_id': 74628,
                                               'metadata': {'eps': 20}}, state='matched', confidence=1)
    for ep in range(1, 21):
        name = f'Nisekoi - {ep:02}.mkv'
        repository.upsert_file(item['id'], name, {'filename': name, 'size': 100, 'mtime_ns': ep,
                                                 'fingerprint': str(ep), 'episode': ep, 'season': 1,
                                                 'episode_kind': 'tv', 'media_info': {'duration': 1440}})
    service = object.__new__(MediaLibraryService)
    service.repository = repository
    service.runtime = inject_media_test_ports(SimpleNamespace(legacy=legacy))
    rows = []
    for row_id, title, subject_id, count in [(50, '伪恋', 74628, 20), (52, '伪恋：', 114758, 12)]:
        rows.append({'id': row_id, 'title': title, 'season': 1, 'status': 'missing',
                     'series_key': f'old-{row_id}', 'bangumi_tv': {'subject': {'id': subject_id}},
                     'summary': {'expected_count': count, 'landed_count': 0},
                     'episode_statuses': [{'episode': ep, 'status': 'missing'} for ep in range(1, count + 1)],
                     'local': {'paths': [], 'files': []}})
    enriched = service.enrich_catalog({'items': rows})['items']
    assert len(enriched) == 2
    first, second = enriched
    assert first['status'] == 'ok'
    assert first['summary']['landed_count'] == 20
    assert first['summary']['local_video_count'] == 20
    assert first['summary']['local_completed_episode_count'] == 20
    assert all(row['status'] == 'complete' for row in first['episode_statuses'])
    assert second['status'] == 'missing'
    assert second['summary']['landed_count'] == 0
    assert first['series_key'] == second['series_key']
    assert [(entry['season'], entry['landed_count']) for entry in first['series_entries']] == [(1, 20), (2, 0)]
    assert rows[0]['status'] == 'missing'  # cached source is never mutated
    state.engine.dispose()

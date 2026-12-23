"""Inputs and controlled filesystem for pure-rule behavior characterization."""
from __future__ import annotations

from pathlib import Path
from types import SimpleNamespace
from typing import Any

RULE_NAMES = {
    'ab_safe_path_segment', 'aggregate_qb_progress', 'chinese_numeral_value',
    'download_progress_line_without_recursing', 'ensure_under_download_root', 'episode_alias_pairs',
    'episode_number_from_detail', 'episode_numbering_plan', 'extract_decimal_episode_label',
    'extract_episode_number', 'extract_rss_episode_label', 'extract_rss_episode_span',
    'extract_special_episode_number', 'filter_matches_title', 'format_size', 'format_speed',
    'host_path_from_container', 'is_collection_title', 'item_requirement_rejections',
    'local_episode_aliases_from_texts', 'magnet_from_source', 'official_episode_numbers',
    'provider_installment_identity', 'qb_file_entries', 'requirement_flags', 'safe_episode_number',
    'same_episode_number', 'source_quality_score', 'title_language_variant', 'title_quality_markers',
    'torrent_hash_from_url',
}


def scenarios(rules: Any, directory: Path) -> dict[str, Any]:
    directory = directory.resolve()
    directory.mkdir(parents=True, exist_ok=True)
    root = directory / 'downloads'
    root.mkdir(exist_ok=True)
    outside = directory / 'outside'
    outside.mkdir(exist_ok=True)
    (root / 'escape').symlink_to(outside, target_is_directory=True)
    (root / 'video.mkv').write_bytes(b'fixture')
    (root / 'linked.mkv').symlink_to(root / 'video.mkv')
    aliases = root / '.qb-aliases'
    aliases.mkdir()
    (aliases / 'internal.mkv').symlink_to(root / 'video.mkv')
    settings = SimpleNamespace(downloads_host=root, path_aliases={'/container': str(root), '/container/shows': str(root / 'media')})
    results: dict[str, Any] = {}

    def normalize(value: Any) -> Any:
        if isinstance(value, (str, Path)):
            return str(value).replace(str(directory), '$ROOT')
        if isinstance(value, dict):
            return {str(key): normalize(item) for key, item in value.items()}
        if isinstance(value, (list, tuple)):
            return [normalize(item) for item in value]
        if isinstance(value, set):
            return sorted(normalize(item) for item in value)
        return value

    def record(name: str, case: str, *args: Any, **kwargs: Any) -> None:
        try:
            value = getattr(rules, name)(*args, **kwargs)
        except Exception as exc:
            value = {'exception': type(exc).__name__, 'message': str(exc)}
        results[name + ':' + case] = normalize(value)

    titles = ['Demo S02E07 [1080p][CHS]', 'Demo 第七话', 'Demo [07v2]', 'Demo [01_12 END]',
              'Demo [CHT_JPN][2160p]', 'Demo S00E03', 'Demo OVA第二话', 'Demo EP 12.5',
              'Demo [12.5]', 'Demo 1920x1080 HEVC 10bit', 'Demo - 21 (78)', 'Demo S02 batch', '']
    for index, title in enumerate(titles):
        for name in ['extract_episode_number', 'extract_rss_episode_span', 'extract_decimal_episode_label',
                     'extract_rss_episode_label', 'extract_special_episode_number', 'is_collection_title',
                     'episode_alias_pairs', 'title_language_variant', 'title_quality_markers']:
            record(name, str(index), title)
    for index, value in enumerate([None, '', 0, '0', '7', '12.5', 12.5, 'bad', -1, '十二', '二十三', '〇七']):
        record('safe_episode_number', str(index), value)
        record('chinese_numeral_value', str(index), value)
        record('same_episode_number', str(index), value, '12.5')
    for index, texts in enumerate([[], ['Demo 1 (73)'], ['Demo 1 (73)', 'Demo 2 (74)'], ['Demo 1 (73)', 'Demo 2 (75)']]):
        record('local_episode_aliases_from_texts', str(index), texts)
        for start in [1, 73]:
            episodes = [{'sort': start + offset, 'ep': offset + 1} for offset in range(3)] + [{'sort': '12.5'}, {'ep': 'bad'}]
            record('episode_numbering_plan', f'{index}-{start}', episodes, texts)
    record('official_episode_numbers', 'mixed', [{'sort': 1}, {'ep': '2'}, {'sort': 12.5}, {'sort': 'bad'}])
    for index, row in enumerate([{'sort': '12.5'}, {'sort': 0, 'ep': 3}, {}]):
        record('episode_number_from_detail', str(index), row)
    for index, requirements in enumerate(['', '1080p 以上 仅简体中文字幕', 'raw ok batch ok', 'Chinese subtitles']):
        record('requirement_flags', str(index), requirements)
        for title_index, title in enumerate(titles[:6]):
            item = {'name': title, 'episode': None if title_index == 3 else 7, 'is_collection': title_index == 3,
                    'hash': 'a' * 40, 'url': 'https://example.test/a.torrent', 'pubdate': 'Wed, 01 Oct 2025 12:00:00 GMT'}
            record('item_requirement_rejections', f'{index}-{title_index}', item, requirements, ['CHT', 'HEVC'], 7)
            record('source_quality_score', f'{index}-{title_index}', item)
    for index, filter_text in enumerate(['CHT', '[bad', 'Demo', '1080', '']):
        record('filter_matches_title', str(index), titles[0], filter_text)
    for index, path in enumerate([None, '', '/downloads', '/downloads/video.mkv', '/downloads/.qb-aliases/internal.mkv',
                                  '/container/shows/a.mkv', '/container/a.mkv', '/container2/a.mkv']):
        record('host_path_from_container', str(index), settings, path)
    for index, target in enumerate([root / 'new.mkv', root / 'linked.mkv', root / 'escape/a.mkv', outside / 'a.mkv']):
        record('ensure_under_download_root', str(index), settings, target)
    record('qb_file_entries', 'multifile', settings, {'name': 'Bundle', 'hash': 'b' * 40, 'save_path': '/downloads'}, [
        {'name': 'show/21.mkv', 'size': 1000, 'progress': .25, 'index': 0},
        {'name': '../escape.mkv', 'size': 1000, 'progress': 1}, {'name': '/absolute.mkv'},
        {'name': 'show\\22.mkv', 'size': 1000, 'progress': 2}, {'name': 'broken', 'size': 'bad'},
    ])
    for index, rows in enumerate([[], [{'size': 1000, 'progress': .25, 'dlspeed': 10}],
                                  [{'size': 1000, 'completed': 2000, 'progress': 1.2}], [{'progress': .5}, {'progress': .2}]]):
        record('aggregate_qb_progress', str(index), rows)
    record('download_progress_line_without_recursing', 'partial', .25, 250, 1000, 10)
    for index, size in enumerate([0, 1024, 1024 ** 3, 'bad']):
        record('format_size', str(index), size)
        record('format_speed', str(index), size)
    for index, value in enumerate(['', 'bad/name:*?', 'Demo 第2季 ', '../unsafe']):
        record('ab_safe_path_segment', str(index), value)
    for index, value in enumerate(['https://example.test/' + 'a' * 40 + '.torrent', 'magnet:?xt=urn:btih:' + 'b' * 40, 'bad']):
        record('torrent_hash_from_url', str(index), value)
    magnets = [("Demo", "https://example.test/" + "A" * 40 + ".torrent", None),
               ("示例 & 第12.5话", None, "B" * 40), (None, None, "C" * 40),
               ("Demo", "https://example.test/no-hash.torrent", None),
               ("Demo", "magnet:?xt=urn:btih:" + "d" * 40, None), (None, None, None)]
    for index, args in enumerate(magnets):
        record('magnet_from_source', str(index), *args)
    for index, item in enumerate([{'bangumi_tv': {'subject_id': 114758}}, {'bangumi_tv': {'subject': {'id': 74628}}},
                                  {'installment_kind': 'ova', 'bangumi_tv': {'subject_id': 114758}}, {}, {'bangumi_tv': {'subject_id': 'bad'}}]):
        record('provider_installment_identity', str(index), item)
    assert {name.split(':')[0] for name in results} == RULE_NAMES
    return results

"""Read-only filesystem observations shared by the frozen oracle and new owner."""
from __future__ import annotations

from pathlib import Path
from types import SimpleNamespace
from unittest.mock import patch


def observations(scanner, root: Path):
    root.mkdir(parents=True, exist_ok=True)
    cases = {}
    stats = {}
    real_stat = Path.stat
    real_iterdir = Path.iterdir

    def file(relative, size=3_000_000, blocks=None):
        path = root / relative
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_bytes(b'unchanged-media-fixture')
        stats[path] = (size, (size + 511) // 512 if blocks is None else blocks)
        return path

    def stat(path, *args, **kwargs):
        actual = real_stat(path, *args, **kwargs)
        if path not in stats:
            return actual
        size, blocks = stats[path]
        return SimpleNamespace(st_mode=actual.st_mode, st_size=size, st_blocks=blocks,
                               st_mtime_ns=1_700_000_000_123_456_789,
                               st_dev=actual.st_dev, st_ino=actual.st_ino, st_ctime_ns=actual.st_ctime_ns)

    def scan(name, directory, qb=None, manual=None):
        cases[name] = scanner.scan_files(directory, qb or {}, manual)

    with patch.object(Path, 'stat', stat), patch.object(Path, 'iterdir',
            lambda path: iter(sorted(real_iterdir(path)))):
        cases['season-aliases'] = {name: scanner.alternate_season_names(name) for name in
                                  ['Season 1', 'Season 01', 'season 2', 'Season 00',
                                   'Season 123', 'Season\t03', 'S1', 'Specials']}
        scan('none', None)
        scan('missing', root / 'missing' / 'Season 1')
        empty = root / 'empty' / 'Season 1'
        empty.mkdir(parents=True)
        scan('empty', empty)
        file('files/Season 1/Show [01].MKV')
        file('files/Season 1/nested/Show [11.5].mp4')
        file('files/Season 1/Show SP01.mkv')
        file('files/Season 1/unknown.webm')
        file('files/Season 1/Show [02].ass', size=100)
        file('files/Season 1/ignored.txt')
        scan('nested-extensions-numbering', root / 'files' / 'Season 1')
        for name, size, blocks in [
            ('exact-2m', 2_000_000, None), ('above-2m', 2_000_001, None),
            ('exact-8m', 8_000_000, 1), ('sparse', 8_000_001, 1),
            ('zero-blocks', 9_000_000, 0), ('below-85', 10_240_000, 16999),
            ('exact-85', 10_240_000, 17000),
        ]:
            path = file(f'{name}/Season 1/Show [01].mkv', size, blocks)
            scan(name, path.parent)
        for name, progress in [('qb-incomplete', .998), ('qb-complete', .999), ('qb-zero', None)]:
            path = file(f'{name}/Season 1/Show [01].mkv')
            scan(name, path.parent, {str(path): {'progress': progress}})
        path = file('qb-parent/Season 1/nested/Show [02].mkv')
        scan('qb-parent-root', root / 'qb-parent' / 'Season 1',
             {str(root / 'qb-parent' / 'Season 1'): {'progress': .999, '_file_root': True}})
        scan('qb-parent-not-root', root / 'qb-parent' / 'Season 1',
             {str(root / 'qb-parent' / 'Season 1'): {'progress': .998}})
        for name, value in [('manual-valid', 3000000), ('manual-mismatch', 1),
                            ('manual-bad-size', 'bad'), ('manual-no-size', None)]:
            path = file(f'{name}/Season 1/Show [01].mkv')
            scan(name, path.parent, {str(path): {'progress': .5}},
                 {str(path): {'size': value}})
        path = file('manual-sparse/Season 1/Show [01].mkv', 9_000_000, 1)
        scan('manual-sparse', path.parent, {}, {str(path): {'size': 9_000_000}})
        file('duplicates/Season 1/B [01].mkv')
        file('duplicates/Season 1/A [01].mp4')
        scan('duplicate-episodes', root / 'duplicates' / 'Season 1')
        # Creating siblings in fixed order preserves the old rglob/iterdir contract.
        file('Alias (2026)/Season 01/Show [01].mkv')
        file('Alias/Season 1/Show [02].mkv')
        file('Alias (2025)/Season 1/Show [03].mkv')
        file('Alias Other/Season 1/Show [04].mkv')
        path = root / 'Alias (2026)' / 'Season 01'
        cases['alias-paths'] = [str(p) for p in scanner.scan_path_candidates(path)]
        scan('title-year-season-aliases', path)
        with patch.object(Path, 'iterdir', side_effect=OSError('unavailable')):
            cases['parent-io-failure'] = [str(p) for p in scanner.scan_path_candidates(path)]

    def normalize(value):
        if isinstance(value, str):
            return value.replace(str(root), '<ROOT>')
        if isinstance(value, list):
            return [normalize(item) for item in value]
        if isinstance(value, dict):
            # File identities vary across filesystems and are covered by the actual playback route.
            return {key: normalize(item) for key, item in value.items() if key != '_scanned_fingerprint'}
        return value
    return normalize(cases)

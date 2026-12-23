"""Modern replay; the oracle is captured from clean d8cd5d2f original source."""
import json
import subprocess
import threading
from types import SimpleNamespace
from unittest import mock

from ab_monitor.playback import subtitles

SRT = b'1\n00:00:01,000 --> 00:00:02,000\ncontrolled\n'
ASS = b'[Events]\nDialogue: 0,0:00:01,0:00:02,Default,,0,0,0,,controlled\n'
VTT = b'WEBVTT\n\n00:00:01.000 --> 00:00:02.000\ncontrolled\n'


def extraction_observation(root, label, codec, index, outcome):
    trace, gets, writes = [], [], []
    path = root / 'video.mkv'
    path.write_bytes(b'controlled-media')
    path.touch()

    def cachekey(p, _stat):
        assert p == path
        return 'original-video-key'

    class Cache:
        def get(self, namespace, key, ttl):
            gets.append((namespace, key, ttl))
            if outcome == 'cache' or (outcome == 'second-cache' and len(gets) > 1):
                return 'WEBVTT\n'
            return None

        def set(self, namespace, key, value):
            writes.append((namespace, key, value))

    lock = threading.Lock()

    def extract(path, *, index, format, ffmpeg, timeout, execution=None, version=None):
        command = [ffmpeg, '-nostdin', '-v', 'error', '-i', str(path), '-map', f'0:{index}',
                   '-c:s', 'copy' if format in {'ass', 'srt'} else 'webvtt', '-f', format, 'pipe:1']
        trace.append({'command': command, 'kwargs': {'stdout': subprocess.PIPE, 'stderr': subprocess.PIPE,
                                                   'timeout': timeout, 'check': False}})
        if outcome == 'timeout':
            raise subprocess.TimeoutExpired(command, timeout)
        if outcome == 'os-error':
            raise OSError('controlled storage failure')
        stdout = ASS if codec in {'ass', 'ssa'} else SRT if codec in {'srt', 'subrip'} else VTT
        values = {'plain': b'00:00:01.000 --> 00:00:02.000\ncontrolled\n', 'bom': b'\xef\xbb\xbf' + VTT,
                  'empty': b'', 'invalid': b'invalid subtitle'}
        stdout = b'x' * (16 * 1024 * 1024 + 1) if outcome == 'huge' else values.get(outcome, stdout)
        return subprocess.CompletedProcess(command, 2 if outcome == 'failed' else 0, stdout, b'controlled diagnostic')

    owner = subtitles.SubtitleService(
        configuration=lambda: SimpleNamespace(ffmpeg_path='controlled-ffmpeg'), cache=Cache(),
        ensure_media_file_path=lambda p: p, extraction_lock=lambda key: lock,
        timestamp=lambda: '2000-01-01T00:00:00', commands=SimpleNamespace(run_subtitle=extract),
    )
    row = {'label': label, 'stream': {'stream_index': index, 'codec': codec}}
    with mock.patch('ab_monitor.playback.subtitle_source.media_cache_key', cachekey):
        try:
            row['result'] = owner.embedded_subtitle_vtt(path, row['stream'])
        except Exception as error:
            row['error'] = {'type': type(error).__name__, 'message': str(error)}
    row.update(trace=trace, reads=gets, writes=writes, source_unchanged=path.read_bytes() == b'controlled-media')
    return row


def health_observation(path, label, previous, status, detail):
    writes, reads = [], []

    class Cache:
        def get(self, namespace, key, ttl):
            reads.append((namespace, key, ttl))
            return previous

        def set(self, namespace, key, value):
            writes.append((namespace, key, value))

    owner = subtitles.SubtitleService(
        configuration=lambda: SimpleNamespace(ffmpeg_path='unused'), cache=Cache(),
        ensure_media_file_path=lambda p: p, extraction_lock=lambda key: threading.Lock(),
        timestamp=lambda: '2000-01-01T00:00:00',
    )
    with mock.patch.object(subtitles, 'video_cache_key', lambda p, **kwargs: 'original-video-key'):
        before = owner.subtitle_health_status(path, 'subtitle-key')
        owner.record_subtitle_health(path, 'subtitle-key', status, detail)
    return {'label': label, 'previous': previous, 'status': status, 'detail': detail, 'result': before,
            'reads': reads, 'writes': writes}


def observations(root):
    cases = [
        ('ass', 'ass', 2, 'success'), ('ssa', 'ssa', 2, 'success'), ('srt', 'srt', 2, 'success'),
        ('subrip', 'subrip', 2, 'success'), ('vtt', 'webvtt', 2, 'success'), ('plain-vtt', 'unknown', 2, 'plain'),
        ('bom', 'webvtt', 2, 'bom'), ('pgs', 'hdmv_pgs_subtitle', 2, 'success'),
        ('invalid-negative', 'srt', -1, 'success'), ('zero-index', 'srt', 0, 'success'),
        ('cached-empty-webvtt', 'srt', 2, 'cache'), ('lock-second-read-hit', 'srt', 2, 'second-cache'),
        ('timeout', 'srt', 2, 'timeout'), ('process-fail', 'srt', 2, 'failed'), ('no-output', 'srt', 2, 'empty'),
        ('invalid-timeline', 'srt', 2, 'invalid'), ('over-16mb', 'srt', 2, 'huge'), ('os-error', 'srt', 2, 'os-error'),
    ]
    rows = [extraction_observation(root, *case) for case in cases]
    for previous, status, detail in [
        (None, 'valid', ''), ({'status': 'valid'}, 'valid', 'changed'),
        ({'status': 'invalid', 'detail': 'bad'}, 'invalid', 'bad'),
        ({'status': 'invalid', 'detail': 'old'}, 'invalid', 'x' * 300), ({'status': 'unknown'}, 'valid', ''),
    ]:
        rows.append(health_observation(root / 'video.mkv', 'health-' + str(len(rows)), previous, status, detail))
    # Same JSON boundary as the independently captured source oracle.
    return json.loads(json.dumps(rows, ensure_ascii=False).replace(str(root), '<ROOT>'))

"""Replay query observations captured from unchanged d8cd5d2f, using new owner only."""
import contextlib
import hashlib
import os
import tempfile
import threading
from pathlib import Path
from types import SimpleNamespace

from ab_monitor.playback.subtitle_mutations import subtitle_file_version, subtitle_version_id
from ab_monitor.playback.subtitle_rules import subtitle_public_id
from ab_monitor.playback.subtitles import SubtitleService

SRT = b'1\n00:00:01,000 --> 00:00:02,000\ncontrolled\n'
VTT = 'WEBVTT\n\n00:00:01.000 --> 00:00:02.000\ncontrolled\n'

def observations(tmp_path):
    rows = []
    for label in ['entries-normal', 'entries-escape', 'resolve-normal', 'resolve-invalid', 'resolve-missing', 'burn-stream', 'burn-local', 'vtt-local', 'vtt-invalid', 'vtt-embedded']:
        with tempfile.TemporaryDirectory(dir=tmp_path) as folder:
            root = Path(folder) / 'media'
            root.mkdir()
            video = root / 'Demo S01E01.mkv'
            video.write_bytes(b'preserve-media')
            local = root / 'Demo S01E01.zh.srt'
            local.write_bytes(b'invalid' if label == 'vtt-invalid' else SRT)
            other = root / 'Demo S01E02.zh.srt'
            other.write_bytes(SRT)
            unrelated = root / 'shared.lrc'
            unrelated.write_text('[00:01.00]shared')
            for p in root.iterdir():
                os.utime(p, (1000000, 1000000))
            if label == 'entries-escape':
                (root / 'escape.srt').symlink_to(root.parent / 'outside-subtitle.srt')
                (root.parent / 'outside-subtitle.srt').write_bytes(SRT)
            if label == 'upload-duplicate':
                (root / 'Demo S01E01.user.srt').write_bytes(SRT)
            owner = SimpleNamespace()
            owner.settings = SimpleNamespace(downloads_host=root)
            owner.app_settings = SimpleNamespace(private_payload=lambda: {'subtitles': {}})
            owner.ensure_media_file_path = lambda p: p
            owner.video_payload = lambda *args, video=video: {'episode': 1, 'file': {'path': video, 'name': video.name}, 'item': {'id': 8, 'title': 'Demo'}}
            embedded = [{'id': 'a' * 24, 'stream_index': 2, 'codec': 'ass', 'format': 'ass', 'name': '内封字幕', 'source': 'embedded', 'deletable': False}, {'id': 'b' * 24, 'stream_index': 3, 'codec': 'srt', 'format': 'srt', 'name': 'invalid track', 'source': 'embedded', 'deletable': False}]
            owner.embedded_subtitle_streams = lambda p, embedded=embedded: embedded
            owner.subtitle_health_status = lambda p, k, **kwargs: 'invalid' if k == 'b' * 24 else 'unknown'
            health = []
            owner.record_subtitle_health = lambda *args, health=health, **kwargs: health.append(args)
            owner.embedded_subtitle_vtt = lambda *args, **kwargs: VTT
            video_port = owner.video_payload
            service = SubtitleService(configuration=lambda: SimpleNamespace(ffmpeg_path='unused'), cache=None, ensure_media_file_path=owner.ensure_media_file_path, extraction_lock=lambda key: threading.Lock(), timestamp=lambda: 'controlled', video=lambda *a, video_port=video_port: video_port(*a), embedded_streams=owner.embedded_subtitle_streams, preferences=lambda: {})
            service.subtitle_health_status = owner.subtitle_health_status
            service.record_subtitle_health = owner.record_subtitle_health
            service.embedded_subtitle_vtt = owner.embedded_subtitle_vtt
            owner = service
            identifier = subtitle_public_id(local)
            before = {p.name: hashlib.sha256(p.read_bytes()).hexdigest() for p in root.iterdir() if p.is_file()}
            known_names = {p.name for p in root.iterdir()}
            row = {'label': label}

            def temp(target, suffix='.tmp'):
                return target.with_name('.' + target.stem + '.controlled' + suffix)
            with contextlib.nullcontext():
                try:
                    if label.startswith('entries'):
                        value = owner.subtitle_entries_for_video_payload(video_port())
                    elif label.startswith('resolve'):
                        value = owner.resolve_subtitle_path(8, 1, 0, 'BAD' if label == 'resolve-invalid' else '0' * 24 if label == 'resolve-missing' else identifier)
                    elif label.startswith('burn'):
                        value = owner.resolve_subtitle_for_transcode(8, 1, 0, 'a' * 24 if label == 'burn-stream' else identifier)
                    elif label.startswith('vtt'):
                        value = owner.subtitle_vtt_payload(8, 1, 0, 'a' * 24 if label == 'vtt-embedded' else identifier)
                    row['result'] = value
                except Exception as exc:
                    row['error'] = {'type': type(exc).__name__, 'message': str(exc)}
            after = {p.name: hashlib.sha256(p.read_bytes()).hexdigest() for p in root.iterdir() if p.is_file()}
            known_names.update(p.name for p in root.iterdir())
            symbols = {subtitle_public_id(root / name): '<ID:' + name + '>' for name in known_names}
            symbols.update({
                subtitle_version_id(root.resolve() / name, subtitle_file_version((root / name).lstat())): '<ID:' + name + '>'
                for name in known_names if (root / name).exists()
            })

            def normalize(v, root=root, symbols=symbols):
                if isinstance(v, Path):
                    return str(v).replace(str(root.resolve()), '<ROOT>').replace(str(root), '<ROOT>')
                if isinstance(v, str):
                    return symbols.get(v, v.replace(str(root.resolve()), '<ROOT>').replace(str(root), '<ROOT>'))
                if isinstance(v, (list, tuple)):
                    return [normalize(x) for x in v]
                if isinstance(v, dict):
                    return {k: '<mtime>' if k == 'mtime' else normalize(x) for k, x in v.items()}
                return v
            row.update(health=health, initial_files=before, final_files=after, source_unchanged=video.read_bytes() == b'preserve-media')
            rows.append(normalize(row))
            if label == 'entries-escape':
                (root.parent / 'outside-subtitle.srt').unlink()
    return rows

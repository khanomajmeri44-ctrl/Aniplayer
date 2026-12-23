import pytest
from ab_monitor.integrations.legacy import build_runtime
from ab_monitor.playback.subtitles import SubtitleService
from runtime_test_support import graph_for, jobs_for
from test_metadata_callers import config_for


def test_actual_current_old_vtt_cannot_read_outside_leaf_symlink(tmp_path):
    rt = build_runtime(config_for(tmp_path), compatibility=False)
    root = tmp_path / 'media'
    root.mkdir()
    source = root / 'video.mkv'
    source.write_bytes(b'preserve-media')
    private = tmp_path / 'outside.srt'
    private.write_text('1\n00:00:01,000 --> 00:00:02,000\ncontrolled-private\n')
    link = root / 'video.srt'
    link.symlink_to(private)
    from ab_monitor.playback.subtitle_rules import subtitle_public_id
    assert not hasattr(rt, '_monitor')
    rt.subtitles.video = lambda *a: {'episode': 1, 'file': {'path': source, 'name': source.name}, 'item': {}}
    rt.subtitles.ensure_media_file_path = lambda p: p
    rt.subtitles.embedded_streams = lambda p: []
    identifier = subtitle_public_id(link)
    try:
        with pytest.raises(ValueError, match='字幕路径越界'):
            rt.subtitles.subtitle_vtt_payload(8, 1, 0, identifier)
        assert source.read_bytes() == b'preserve-media' and 'controlled-private' in private.read_text()
        assert link.is_symlink()
    finally:
        rt.close()


def test_new_owner_has_all_five_query_methods():
    for name in ['subtitle_entries_for_video_payload', 'resolve_subtitle_for_transcode', 'subtitle_payload',
                 'resolve_subtitle_path', 'subtitle_vtt_payload']:
        assert callable(getattr(SubtitleService, name, None)), name


def test_original_ten_query_observations_except_declared_outside_link(tmp_path):
    import json
    from pathlib import Path

    from local_subtitle_parity_scenarios import observations
    expected = json.loads((Path(__file__).parent / 'fixtures/local_subtitle_query_original.json').read_text())
    assert len(expected) == 10
    outside = expected[1]
    assert outside['label'] == 'entries-escape'
    assert any(row['name'] == 'escape.srt' for row in outside['result'])
    # One deliberate security correction, with the original record retained.
    outside['result'] = [row for row in outside['result'] if row['name'] != 'escape.srt']
    actual = observations(tmp_path)
    for left, right in zip(actual, expected, strict=True):
        assert left == right, {k: (left.get(k), right.get(k)) for k in left.keys() | right.keys() if left.get(k) != right.get(k)}


def test_ordinary_lookup_keeps_broken_directory_and_foreign_links_separate(tmp_path):
    import threading
    from pathlib import Path
    from types import SimpleNamespace

    from ab_monitor.playback.subtitle_rules import subtitle_public_id
    root = tmp_path / 'media'
    root.mkdir()
    source = root / 'video.mkv'
    source.write_bytes(b'preserve')
    (root / '00-broken.srt').symlink_to(root / 'missing.srt')
    outside = tmp_path / 'outside.srt'
    outside.write_text('private')
    (root / '01-foreign.srt').symlink_to(outside)
    (root / '02-directory.srt').mkdir()
    local = root / 'video.srt'
    local.write_text('1\n00:00:01,000 --> 00:00:02,000\ncontrolled\n')
    service = SubtitleService(configuration=lambda: SimpleNamespace(ffmpeg_path='unused'), cache=None,
        ensure_media_file_path=lambda p: p, extraction_lock=lambda _: threading.Lock(), timestamp=lambda: '',
        video=lambda *a: {'episode': 1, 'file': {'path': source, 'name': source.name}}, embedded_streams=lambda p: [])
    assert service.resolve_subtitle_path(8, 1, 0, subtitle_public_id(local)) == local
    with pytest.raises(FileNotFoundError):
        service.resolve_subtitle_path(8, 1, 0, subtitle_public_id(root / '02-directory.srt'))
    with pytest.raises(ValueError, match='字幕路径越界'):
        service.resolve_subtitle_path(8, 1, 0, subtitle_public_id(root / '01-foreign.srt'))
    assert isinstance(service.resolve_subtitle_path(8, 1, 0, subtitle_public_id(local)), Path)

@pytest.mark.parametrize('expression', [
    'monitor.subtitle_payload(1, 2)',
    "lookup = monitor.resolve_subtitle_path\nlookup(1,2,0,'id')",
    "getattr(monitor, 'subtitle_vtt_payload')(1,2,0,'id')",
    "from operator import attrgetter\nattrgetter('resolve_subtitle_for_transcode')(monitor)",
    'monitor.subtitle_entries_for_video_payload(payload)',
    'legacy.subtitle_public_id(path)',
])
def test_gate_rejects_old_query_and_identity_binding_in_composition(tmp_path, expression):
    import runpy
    from pathlib import Path
    checker = runpy.run_path(str(Path(__file__).resolve().parents[1] / 'tools/check_legacy_boundaries.py'))
    target = tmp_path / 'backend/ab_monitor/integrations/legacy.py'
    target.parent.mkdir(parents=True)
    target.write_text(expression)
    assert checker['main'](['--root', str(tmp_path)]) == 1


def test_gate_rejects_duplicate_query_owner(tmp_path):
    import runpy
    from pathlib import Path
    checker = runpy.run_path(str(Path(__file__).resolve().parents[1] / 'tools/check_legacy_boundaries.py'))
    (tmp_path / 'backend/ab_monitor').mkdir(parents=True)
    (tmp_path / 'ab_bangumi_monitor.py').write_text('class Monitor:\n    def subtitle_payload(self,a,b,file_index=0):\n        return {}\n')
    assert checker['main'](['--root', str(tmp_path)]) == 1

@pytest.mark.parametrize('interruption', ['cancel', 'reclaim'])
@pytest.mark.parametrize('outcome', ['success', 'error'])
def test_sqlite_local_read_late_results_never_commit_health(tmp_path, interruption, outcome):
    import threading
    import time
    from types import SimpleNamespace

    from ab_monitor.capabilities.external import external_execution
    from ab_monitor.jobs import JobActor, JobSubmission
    from ab_monitor.jobs.execution import ExecutionCanceled, ExecutionLost
    from ab_monitor.playback.rules import video_cache_key
    from ab_monitor.playback.subtitle_rules import subtitle_public_id
    rt = build_runtime(config_for(tmp_path), compatibility=False)
    root = tmp_path / 'media'
    root.mkdir()
    source, local = root / 'video.mkv', root / 'video.srt'
    source.write_bytes(b'preserve-media')
    local.write_bytes(b'1\n00:00:01,000 --> 00:00:02,000\ncontrolled\n')
    owner = rt.subtitles
    owner.video = lambda *a: {'episode': 1, 'file': {'path': source, 'name': source.name}}
    owner.ensure_media_file_path, owner.embedded_streams = lambda p: p, lambda p: []
    jobs, actor = jobs_for(rt), JobActor(user_id='owner')
    identifier = jobs.submit(JobSubmission(job_type='agent_search', title='local subtitle', actor=actor)).job['id']
    claim = jobs.claim(identifier)
    context = jobs.execution_context(identifier, claim.token)
    entered, release = threading.Event(), threading.Event()
    values, errors = [], []
    original = owner.local_files
    def content(path, root, **kwargs):
        entered.set()
        assert release.wait(10)
        if outcome == 'error':
            raise OSError('controlled late read failure')
        return local.read_bytes()
    owner.local_files = SimpleNamespace(paths=original.paths, content=content)
    wanted = subtitle_public_id(local)
    def execute():
        try:
            with external_execution(context.checkpoint, context.commit):
                values.append(owner.subtitle_vtt_payload(8, 1, 0, wanted))
        except Exception as error:
            errors.append(error)
    worker = threading.Thread(target=execute)
    worker.start()
    try:
        assert entered.wait(5)
        started = time.monotonic()
        for _ in range(100):
            assert jobs.get(identifier)['status'] == 'running'
        assert time.monotonic() - started < 5
        if interruption == 'cancel':
            jobs.job_action({'job_id': identifier, 'action': 'cancel'}, actor)
        else:
            jobs.recover_after_restart(requeue=True)
            assert jobs.claim(identifier).ok
    finally:
        release.set()
        worker.join(5)
    try:
        assert not worker.is_alive() and not values
        assert len(errors) == 1 and isinstance(errors[0], ExecutionCanceled if interruption == 'cancel' else ExecutionLost)
        assert rt.repository.get_cache_entry('subtitle_health', f'{video_cache_key(source)}:{wanted}') is None
        assert source.read_bytes() == b'preserve-media' and b'controlled' in local.read_bytes()
    finally:
        rt.close()


def test_inside_alias_identity_content_and_100_warm_reads_do_not_write(tmp_path):
    from ab_monitor.playback.subtitle_rules import subtitle_public_id
    rt = build_runtime(config_for(tmp_path), compatibility=False)
    root = tmp_path / 'media'
    root.mkdir()
    source, local = root / 'video.mkv', root / 'video.srt'
    source.write_bytes(b'preserve-media')
    local.write_bytes(b'1\n00:00:01,000 --> 00:00:02,000\ncontrolled\n')
    alias = root / 'video.zh.srt'
    alias.symlink_to(local)
    service = rt.subtitles
    payload = {'episode': 1, 'file': {'path': source, 'name': source.name}}
    service.video = lambda *a: payload
    service.ensure_media_file_path, service.embedded_streams = lambda p: p, lambda p: []
    service.preferences = lambda: {'opensubtitles_enabled': True, 'opensubtitles_api_key': 'controlled-secret'}
    wanted = subtitle_public_id(alias)
    assert wanted == subtitle_public_id(local)
    try:
        assert 'controlled' in service.subtitle_vtt_payload(8, 1, 0, wanted)
        versioned_ids = [row["id"] for row in service.subtitle_payload(8, 1)["subtitles"]]
        assert len(set(versioned_ids)) == 2 and wanted not in versioned_ids
        for identifier in versioned_ids:
            assert 'controlled' in service.subtitle_vtt_payload(8, 1, 0, identifier)
        cache = service.cache
        def forbid(*args):
            raise AssertionError('warm subtitle query wrote state')
        from types import SimpleNamespace
        service.cache = SimpleNamespace(get=cache.get, set=forbid)
        for _ in range(100):
            result = service.subtitle_payload(8, 1)
            assert result['opensubtitles'] == {'enabled': True, 'configured': True}
            assert 'controlled-secret' not in repr(result)
            assert [row['id'] for row in result['subtitles']] == versioned_ids
            assert 'controlled' in service.subtitle_vtt_payload(8, 1, 0, wanted)
        assert source.read_bytes() == b'preserve-media' and alias.is_symlink()
    finally:
        rt.close()


def test_guard_read_rejects_leaf_changed_during_actual_fd_read(tmp_path, monkeypatch):
    import os

    from ab_monitor.media_storage import MediaStorageGuard
    root = tmp_path / 'media'
    root.mkdir()
    local, outside = root / 'video.srt', tmp_path / 'outside.srt'
    local.write_bytes(b'controlled-valid-local')
    outside.write_bytes(b'controlled-private')
    alias = root / 'alias.srt'
    alias.symlink_to(local)
    original = os.fdopen
    class SwitchOnRead:
        def __init__(self, descriptor, mode):
            self.handle = original(descriptor, mode)
        def __enter__(self):
            return self
        def __exit__(self, *args):
            self.handle.close()
        def fileno(self):
            return self.handle.fileno()
        def read(self, *args):
            alias.unlink()
            alias.symlink_to(outside)
            return self.handle.read(*args)
    monkeypatch.setattr(os, 'fdopen', SwitchOnRead)
    with pytest.raises(ValueError, match='字幕路径越界'):
        MediaStorageGuard().read_subtitle_bytes(alias, root, timeout=1)
    assert local.read_bytes() == b'controlled-valid-local' and outside.read_bytes() == b'controlled-private'


def test_guard_canceled_read_keeps_physical_deadline_and_new_reader_context(tmp_path, monkeypatch):
    import os
    import threading
    import time

    from ab_monitor.capabilities.external import ContextExternalExecution, external_execution
    from ab_monitor.jobs.execution import ExecutionCanceled
    from ab_monitor.media_storage import MediaStorageGuard, MediaStorageHang
    root = tmp_path / 'media'
    root.mkdir()
    local = root / 'video.srt'
    local.write_bytes(b'controlled')
    entered, release, canceled = threading.Event(), threading.Event(), threading.Event()
    errors = []
    original = os.fdopen
    class BlockOnRead:
        def __init__(self, descriptor, mode):
            self.handle = original(descriptor, mode)
        def __enter__(self):
            return self
        def __exit__(self, *args):
            self.handle.close()
        def fileno(self):
            return self.handle.fileno()
        def read(self, *args):
            entered.set()
            assert release.wait(5)
            return self.handle.read(*args)
    monkeypatch.setattr(os, 'fdopen', BlockOnRead)
    guard = MediaStorageGuard()
    def checkpoint():
        if canceled.is_set():
            raise ExecutionCanceled('controlled canceled reader')
    def reader():
        try:
            with external_execution(checkpoint):
                guard.read_subtitle_bytes(local, root, timeout=.25, execution=ContextExternalExecution())
        except Exception as error:
            errors.append(error)
    worker = threading.Thread(target=reader)
    worker.start()
    try:
        assert entered.wait(2)
        canceled.set()
        worker.join(2)
        assert not worker.is_alive() and len(errors) == 1 and isinstance(errors[0], ExecutionCanceled)
        deadline = time.monotonic() + 2
        while not guard.check_blocked(local) and time.monotonic() < deadline:
            time.sleep(.01)
        assert guard.check_blocked(local)
        with pytest.raises(MediaStorageHang):
            guard.read_subtitle_bytes(local, root, timeout=.1)
    finally:
        release.set()
        worker.join(2)
    assert local.read_bytes() == b'controlled'


def test_subtitle_query_independent_child_import_and_content(tmp_path):
    import os
    import subprocess
    import sys
    from pathlib import Path
    backend = Path(__file__).resolve().parents[1] / 'backend'
    script = '''
import sys,threading
from pathlib import Path
from types import SimpleNamespace
from ab_monitor.playback.subtitles import SubtitleService
from ab_monitor.playback.subtitle_rules import subtitle_public_id
root=Path(sys.argv[1]);source=root/'video.mkv';source.write_bytes(b'preserve')
local=root/'video.srt';local.write_text('1\\n00:00:01,000 --> 00:00:02,000\\ncontrolled\\n')
owner=SubtitleService(configuration=lambda:SimpleNamespace(ffmpeg_path='unused'),cache=None,
 ensure_media_file_path=lambda p:p,extraction_lock=lambda key:threading.Lock(),timestamp=lambda:'',
 video=lambda *a:{'episode':1,'file':{'path':source,'name':source.name}},embedded_streams=lambda p:[])
assert 'controlled' in owner.subtitle_vtt_payload(8,1,0,subtitle_public_id(local))
assert not any('ab_bangumi_monitor' in n or 'ab_monitor_legacy_core' in n for n in sys.modules)
assert Path(sys.modules['ab_monitor.playback.subtitles'].__file__).resolve().is_relative_to(Path(sys.argv[2]))
assert source.read_bytes()==b'preserve'
'''
    result = subprocess.run([sys.executable, '-c', script, str(tmp_path), str(backend)],
        env={**os.environ, 'PYTHONPATH': str(backend)}, capture_output=True, text=True, timeout=20)
    assert result.returncode == 0, result.stderr


def test_original_path_identity_including_unicode_and_parent_normalization():
    import json
    from pathlib import Path

    from ab_monitor.playback.subtitle_rules import subtitle_public_id
    rows = json.loads((Path(__file__).parent / 'fixtures/subtitle_identity_original.json').read_text())
    assert len(rows) == 3
    for row in rows:
        assert subtitle_public_id(Path(row['path'])) == row['id']


def test_runtime_query_ports_point_to_actual_new_owners(tmp_path):
    rt = build_runtime(config_for(tmp_path), compatibility=False)
    try:
        assert rt.subtitles is graph_for(rt).subtitles
        assert rt.subtitles.video.__self__ is rt.playback_sources
        assert rt.subtitles.embedded_streams.__self__ is rt.embedded_media
    finally:
        rt.close()


@pytest.mark.parametrize('name', ['subtitle_entries_for_video_payload', 'resolve_subtitle_for_transcode',
                                  'subtitle_payload', 'resolve_subtitle_path', 'subtitle_vtt_payload'])
def test_gate_detects_missing_query_facade(tmp_path, name):
    import ast
    import runpy
    from pathlib import Path
    root = Path(__file__).resolve().parents[1]
    checker = runpy.run_path(str(root / 'tools/check_legacy_boundaries.py'))
    tree = ast.parse((root / 'ab_bangumi_monitor.py').read_text())
    owner = next(n for n in tree.body if isinstance(n, ast.ClassDef) and n.name == 'Monitor')
    owner.body = [n for n in owner.body if not isinstance(n, ast.FunctionDef) or n.name != name]
    (tmp_path / 'backend/ab_monitor').mkdir(parents=True)
    (tmp_path / 'ab_bangumi_monitor.py').write_text(ast.unparse(tree))
    assert any('missing subtitle service facade ' + name in v for v in checker['embedded_ownership_violations'](tmp_path))


def test_shared_query_owner_keeps_two_thread_execution_contexts_separate(tmp_path):
    import threading
    from types import SimpleNamespace

    from ab_monitor.capabilities.external import external_execution
    from ab_monitor.jobs.execution import ExecutionCanceled
    from ab_monitor.playback.subtitle_rules import subtitle_public_id
    root = tmp_path / 'media'
    root.mkdir()
    source = root / 'video.mkv'
    source.write_bytes(b'preserve-media')
    first, second = root / 'first.srt', root / 'second.srt'
    for path in [first, second]:
        path.write_text('1\n00:00:01,000 --> 00:00:02,000\n' + path.name + '\n')
    owner = SubtitleService(configuration=lambda: SimpleNamespace(ffmpeg_path='unused'), cache=None,
        ensure_media_file_path=lambda p: p, extraction_lock=lambda key: threading.Lock(), timestamp=lambda: '',
        video=lambda *a: {'episode': 1, 'file': {'path': source, 'name': source.name}}, embedded_streams=lambda p: [])
    original = owner.local_files
    barrier, canceled = threading.Barrier(2), threading.Event()
    commits, values, errors = [], {}, {}
    def content(path, root, **kwargs):
        barrier.wait(5)
        canceled.set()
        return path.read_bytes()
    owner.local_files = SimpleNamespace(paths=original.paths, content=content)
    def run(path):
        def checkpoint():
            if path == first and canceled.is_set():
                raise ExecutionCanceled('first canceled')
        def commit(operation):
            commits.append(path.name)
            return operation()
        try:
            with external_execution(checkpoint, commit):
                values[path.name] = owner.subtitle_vtt_payload(8, 1, 0, subtitle_public_id(path))
        except Exception as error:
            errors[path.name] = error
    threads = [threading.Thread(target=run, args=(path,)) for path in [first, second]]
    for worker in threads:
        worker.start()
    for worker in threads:
        worker.join(5)
    assert not any(worker.is_alive() for worker in threads)
    assert isinstance(errors.get(first.name), ExecutionCanceled) and second.name not in errors
    assert list(values) == [second.name] and second.name in values[second.name] and not commits
    assert source.read_bytes() == b'preserve-media'

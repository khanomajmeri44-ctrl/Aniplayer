import json
from pathlib import Path
from types import SimpleNamespace

import pytest
from ab_monitor.media_storage import MediaStorageGuard
from ab_monitor.playback.subtitles import SubtitleService
from runtime_test_support import graph_for, jobs_for


def test_service_is_independent_owner():
    assert SubtitleService.__module__ == 'ab_monitor.playback.subtitles'


def test_fixed_process_rejects_unknown_format_and_negative_stream(tmp_path):
    source = tmp_path / 'source.mkv'
    source.write_bytes(b'preserve')
    guard = MediaStorageGuard()
    for index, fmt in [(-1, 'srt'), (1, 'mp4'), (1, '../cache')]:
        with pytest.raises(ValueError):
            guard.run_subtitle(source, index=index, format=fmt, ffmpeg='unused', timeout=1)
    assert source.read_bytes() == b'preserve'


def test_runtime_has_actual_subtitle_service(tmp_path):
    from ab_monitor.integrations.legacy import build_runtime
    from test_metadata_callers import config_for
    runtime = build_runtime(config_for(tmp_path), compatibility=False)
    try:
        assert isinstance(getattr(runtime, 'subtitles', None), SubtitleService)
        assert runtime.subtitles is graph_for(runtime).subtitles
    finally:
        runtime.close()


def test_23_source_proven_original_extraction_and_health_observations(tmp_path):
    from embedded_subtitle_parity_scenarios import observations
    expected = json.loads((Path(__file__).parent / 'fixtures/embedded_subtitle_original.json').read_text())
    assert len(expected) == 23 and observations(tmp_path) == expected


@pytest.mark.parametrize('interruption', ['cancel', 'reclaim'])
@pytest.mark.parametrize('outcome', ['success', 'error'])
def test_sqlite_execution_fences_late_result_error_and_cache(tmp_path, interruption, outcome):
    import subprocess
    import threading
    import time

    from ab_monitor.capabilities.external import external_execution
    from ab_monitor.integrations.legacy import build_runtime
    from ab_monitor.jobs import JobActor, JobSubmission
    from ab_monitor.jobs.execution import ExecutionCanceled, ExecutionLost
    from test_metadata_callers import config_for

    rt = build_runtime(config_for(tmp_path), compatibility=False)
    owner = rt.subtitles
    source = tmp_path / 'video.mkv'
    source.write_bytes(b'controlled-media')
    owner.ensure_media_file_path = lambda p: p
    jobs, actor = jobs_for(rt), JobActor(user_id='owner')
    identifier = jobs.submit(JobSubmission(job_type='agent_search', title='subtitle', actor=actor)).job['id']
    claim = jobs.claim(identifier)
    context = jobs.execution_context(identifier, claim.token)
    entered, release = threading.Event(), threading.Event()
    values, errors = [], []

    def extract(path, **kwargs):
        entered.set()
        assert release.wait(10)
        if outcome == 'error':
            raise OSError('controlled late I/O failure')
        return subprocess.CompletedProcess([], 0, b'1\n00:00:01,000 --> 00:00:02,000\ncontrolled\n', b'')

    owner.commands = SimpleNamespace(run_subtitle=extract)

    def execute():
        try:
            with external_execution(context.checkpoint, context.commit):
                values.append(owner.embedded_subtitle_vtt(source, {'stream_index': 2, 'codec': 'srt'}))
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
        from ab_monitor.playback.rules import video_cache_key
        key = f'{video_cache_key(source)}:2:srt:vtt-v4'
        assert not worker.is_alive() and not values
        assert len(errors) == 1 and isinstance(errors[0], ExecutionCanceled if interruption == 'cancel' else ExecutionLost)
        assert rt.repository.get_cache_entry('embedded_subtitle_vtt', key) is None
        assert source.read_bytes() == b'controlled-media'
    finally:
        rt.close()


def test_history_sqlite_hit_and_health_noop_do_not_write_or_launch(tmp_path):
    from ab_monitor.integrations.legacy import build_runtime
    from ab_monitor.playback.rules import video_cache_key
    from test_metadata_callers import config_for

    rt = build_runtime(config_for(tmp_path), compatibility=False)
    source = tmp_path / 'video.mkv'
    source.write_bytes(b'preserve')
    owner = rt.subtitles
    owner.ensure_media_file_path = lambda p: p
    key = f'{video_cache_key(source)}:2:srt:vtt-v4'
    health_key = f'{video_cache_key(source)}:track'
    rt.repository.set_cache('embedded_subtitle_vtt', key, 'WEBVTT\n')
    rt.repository.set_cache('subtitle_health', health_key, {'status': 'valid', 'future': {'unknown': 'preserve'}})
    rt.repository.set_cache('unrelated-subtitle-future', 'key', {'untouched': True})
    before = [rt.repository.get_cache_entry(n, k) for n, k in [('embedded_subtitle_vtt', key), ('subtitle_health', health_key), ('unrelated-subtitle-future', 'key')]]

    def forbidden(*args, **kwargs):
        raise AssertionError('warm read wrote or launched')

    owner.commands = SimpleNamespace(run_subtitle=forbidden)
    cache = owner.cache
    owner.cache = SimpleNamespace(get=cache.get, set=forbidden)
    try:
        for _ in range(100):
            assert owner.embedded_subtitle_vtt(source, {'stream_index': 2, 'codec': 'srt'}) == 'WEBVTT\n'
            assert owner.subtitle_health_status(source, 'track') == 'valid'
            owner.record_subtitle_health(source, 'track', 'valid', 'changed')
        after = [rt.repository.get_cache_entry(n, k) for n, k in [('embedded_subtitle_vtt', key), ('subtitle_health', health_key), ('unrelated-subtitle-future', 'key')]]
        assert before == after
    finally:
        rt.close()


def test_waiting_extraction_lock_is_cancelable(tmp_path):
    import threading

    from ab_monitor.capabilities.external import external_execution
    from ab_monitor.jobs.execution import ExecutionCanceled
    from embedded_subtitle_parity_scenarios import VTT

    source = tmp_path / 'video.mkv'
    source.write_bytes(b'controlled-media')
    lock, canceled = threading.Lock(), threading.Event()
    lock.acquire()
    calls, errors = [], []
    owner = SubtitleService(configuration=lambda: SimpleNamespace(ffmpeg_path='unused'), cache=None,
                            ensure_media_file_path=lambda p: p, extraction_lock=lambda key: lock,
                            timestamp=lambda: '', commands=SimpleNamespace(run_subtitle=lambda *a, **k: calls.append(VTT)))

    def check():
        if canceled.is_set():
            raise ExecutionCanceled('canceled')

    def execute():
        try:
            with external_execution(check):
                owner.embedded_subtitle_vtt(source, {'stream_index': 2, 'codec': 'srt'})
        except Exception as error:
            errors.append(error)

    worker = threading.Thread(target=execute)
    worker.start()
    canceled.set()
    worker.join(2)
    lock.release()
    assert not worker.is_alive() and not calls and len(errors) == 1 and isinstance(errors[0], ExecutionCanceled)


@pytest.mark.parametrize('codec', ['srt', 'ass'])
def test_real_mkv_subtitle_extraction_uses_fixed_ffmpeg_and_preserves_sources(tmp_path, codec):
    import hashlib
    import shutil
    import subprocess
    import threading

    from embedded_subtitle_parity_scenarios import SRT

    ffmpeg = shutil.which('ffmpeg')
    if ffmpeg is None:
        pytest.skip('FFmpeg unavailable; must be separately accepted on test server')
    subtitle = tmp_path / 'input.srt'
    subtitle.write_bytes(SRT)
    video = tmp_path / 'synthetic.mkv'
    command = [ffmpeg, '-nostdin', '-v', 'error', '-f', 'lavfi', '-i', 'color=s=160x90:r=10:d=4',
               '-f', 'lavfi', '-i', 'sine=frequency=440:duration=4', '-i', str(subtitle),
               '-map', '0:v', '-map', '1:a', '-map', '2:s', '-c:v', 'mpeg4', '-c:a', 'pcm_s16le', '-c:s', codec, str(video)]
    result = subprocess.run(command, capture_output=True, timeout=30)
    assert result.returncode == 0, result.stderr.decode()
    before = [hashlib.sha256(p.read_bytes()).hexdigest() for p in [video, subtitle]]
    owner = SubtitleService(configuration=lambda: SimpleNamespace(ffmpeg_path=ffmpeg), cache=None,
                            ensure_media_file_path=lambda p: p, extraction_lock=lambda key: threading.Lock(), timestamp=lambda: '')
    text = owner.embedded_subtitle_vtt(video, {'stream_index': 2, 'codec': codec})
    assert 'controlled' in text and '00:00:01.000 --> 00:00:02.000' in text and text.startswith('WEBVTT')
    assert before == [hashlib.sha256(p.read_bytes()).hexdigest() for p in [video, subtitle]]


def test_process_queue_cancellation_never_launches_and_keeps_contexts_separate(tmp_path, monkeypatch):
    import subprocess
    import threading

    from ab_monitor.capabilities.external import ContextExternalExecution, external_execution
    from ab_monitor.jobs.execution import ExecutionCanceled

    guard = MediaStorageGuard()
    source = tmp_path / 'video.mkv'
    source.write_bytes(b'controlled')
    entered, release, canceled = threading.Event(), threading.Event(), threading.Event()
    errors, calls = [], []

    def block():
        entered.set()
        assert release.wait(5)
        return None

    blocker = threading.Thread(target=lambda: guard._run(source, ('occupied',), 5, block))
    blocker.start()
    assert entered.wait(2)
    monkeypatch.setattr(subprocess, 'Popen', lambda *a, **k: calls.append(a))

    def check():
        if canceled.is_set():
            raise ExecutionCanceled('canceled while queued')

    def queued():
        try:
            with external_execution(check):
                guard.run_subtitle(source, index=2, format='srt', ffmpeg='controlled', timeout=2, execution=ContextExternalExecution())
        except Exception as error:
            errors.append(error)

    waiter = threading.Thread(target=queued)
    waiter.start()
    canceled.set()
    waiter.join(2)
    release.set()
    blocker.join(2)
    assert not waiter.is_alive() and not blocker.is_alive() and not calls
    assert len(errors) == 1 and isinstance(errors[0], ExecutionCanceled)
    assert not guard._inflight and not guard.check_blocked(source)


@pytest.mark.parametrize('source', [
    'value = monitor.embedded_subtitle_vtt(path, stream)',
    'old = monitor\nvalue = old.subtitle_health_status(path, track)',
    'value = getattr(monitor, "record_subtitle_health")(path, track, "valid")',
    'from operator import attrgetter\nvalue = attrgetter("embedded_subtitle_vtt")(monitor)',
])
def test_composition_cannot_bind_old_subtitle_service_methods(tmp_path, source):
    import importlib.util
    root = Path(__file__).resolve().parents[1]
    spec = importlib.util.spec_from_file_location('subtitle_boundaries', root / 'tools/check_legacy_boundaries.py')
    checker = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(checker)
    target = tmp_path / 'backend/ab_monitor/integrations/legacy.py'
    target.parent.mkdir(parents=True)
    target.write_text(source)
    messages = checker.find_violations(target, tmp_path)
    assert any('embedded' in value or 'subtitle service' in value for value in messages), messages


def test_fixed_process_bounds_stdout_and_stderr_and_uses_pipe_only(tmp_path, monkeypatch):
    import io
    import subprocess
    calls = []

    class Process:
        returncode = 0
        def __init__(self, stdout):
            self.stdout = io.BytesIO(stdout)
            self.stderr = io.BytesIO(b'e' * 100_000)
        def poll(self):
            return 0
        def wait(self):
            return 0

    source = tmp_path / 'source.mkv'
    source.write_bytes(b'preserve')
    def start(command, **kwargs):
        calls.append(command)
        return Process(b'small')
    monkeypatch.setattr(subprocess, 'Popen', start)
    result = MediaStorageGuard().run_subtitle(source, index=2, format='srt', ffmpeg='controlled', timeout=2)
    assert result.stdout == b'small' and len(result.stderr) == 64 * 1024 + 1
    assert calls == [['controlled', '-nostdin', '-v', 'error', '-i', str(source), '-map', '0:2', '-c:s', 'copy', '-f', 'srt', 'pipe:1']]
    monkeypatch.setattr(subprocess, 'Popen', lambda *a, **k: Process(b'x' * (16 * 1024 * 1024 + 10)))
    with pytest.raises(ValueError, match='字幕数据过大'):
        MediaStorageGuard().run_subtitle(source, index=2, format='srt', ffmpeg='controlled', timeout=2)
    assert source.read_bytes() == b'preserve'


def test_two_sqlite_scopes_do_not_share_cancellation_or_result(tmp_path):
    import subprocess
    import threading

    from ab_monitor.capabilities.external import external_execution
    from ab_monitor.integrations.legacy import build_runtime
    from ab_monitor.jobs import JobActor, JobSubmission
    from ab_monitor.jobs.execution import ExecutionCanceled
    from test_metadata_callers import config_for
    rt = build_runtime(config_for(tmp_path), compatibility=False)
    owner = rt.subtitles
    owner.ensure_media_file_path = lambda p: p
    jobs, actor = jobs_for(rt), JobActor(user_id='owner')
    identifiers = [jobs.submit(JobSubmission(job_type='agent_search', title=str(i), actor=actor)).job['id'] for i in range(2)]
    contexts = [jobs.execution_context(i, jobs.claim(i).token) for i in identifiers]
    barrier = threading.Barrier(3)
    release = threading.Event()
    values, errors = {}, {}
    paths = [tmp_path / f'video-{i}.mkv' for i in range(2)]
    for path in paths:
        path.write_bytes(b'controlled')
    def extract(path, **kwargs):
        barrier.wait(timeout=5)
        assert release.wait(5)
        return subprocess.CompletedProcess([], 0, b'1\n00:00:01,000 --> 00:00:02,000\ncontrolled\n', b'')
    owner.commands = SimpleNamespace(run_subtitle=extract)
    def execute(index):
        try:
            with external_execution(contexts[index].checkpoint, contexts[index].commit):
                values[index] = owner.embedded_subtitle_vtt(paths[index], {'stream_index': 2, 'codec': 'srt'})
        except Exception as error:
            errors[index] = error
    workers = [threading.Thread(target=execute, args=(i,)) for i in range(2)]
    for worker in workers:
        worker.start()
    try:
        barrier.wait(timeout=5)
        jobs.job_action({'job_id': identifiers[0], 'action': 'cancel'}, actor)
    finally:
        release.set()
        for worker in workers:
            worker.join(5)
    try:
        assert all(not worker.is_alive() for worker in workers)
        assert set(values) == {1} and set(errors) == {0} and isinstance(errors[0], ExecutionCanceled)
        assert 'controlled' in values[1]
    finally:
        rt.close()


def test_independent_child_runs_service_without_loading_core(tmp_path):
    import os
    import subprocess
    import sys
    source = tmp_path / 'source.mkv'
    source.write_bytes(b'preserve')
    root = Path(__file__).resolve().parents[1]
    script = '''import importlib.abc,sys,threading,subprocess
from pathlib import Path
from types import SimpleNamespace
class Refuse(importlib.abc.MetaPathFinder):
    def find_spec(self,name,*args):
        if name in {'ab_bangumi_monitor','ab_monitor_legacy_core'}: raise AssertionError(name)
sys.meta_path.insert(0,Refuse())
from ab_monitor.playback.subtitles import SubtitleService
p=Path(sys.argv[1]);calls=[]
def extract(path,**kwargs):
    calls.append(kwargs)
    return subprocess.CompletedProcess([],0,b'1\\n00:00:01,000 --> 00:00:02,000\\ncontrolled\\n',b'')
service=SubtitleService(configuration=lambda:SimpleNamespace(ffmpeg_path='controlled'),cache=None,ensure_media_file_path=lambda p:p,extraction_lock=lambda key:threading.Lock(),timestamp=lambda:'',commands=SimpleNamespace(run_subtitle=extract))
assert 'controlled' in service.embedded_subtitle_vtt(p,{'stream_index':2,'codec':'srt'})
assert len(calls)==1 and p.read_bytes()==b'preserve'
assert not {'ab_bangumi_monitor','ab_monitor_legacy_core'} & sys.modules.keys()
print('independent-service-pass')
'''
    child = subprocess.run([sys.executable, '-c', script, str(source)], cwd=root,
                           env={**os.environ, 'PYTHONPATH': str(root / 'backend')}, capture_output=True, text=True, timeout=20)
    assert child.returncode == 0, child.stderr
    assert child.stdout.strip() == 'independent-service-pass'


@pytest.mark.parametrize('bad', ['relative', 'boolean-index', 'infinite-timeout', 'nan-timeout', 'over-deadline'])
def test_fixed_process_invalid_request_never_starts(tmp_path, monkeypatch, bad):
    import subprocess
    source = tmp_path / 'source.mkv'
    source.write_bytes(b'preserve')
    kwargs = dict(index=2, format='srt', ffmpeg='controlled', timeout=1)
    if bad == 'relative':
        source = Path('source.mkv')
    elif bad == 'boolean-index':
        kwargs['index'] = True
    elif bad == 'infinite-timeout':
        kwargs['timeout'] = float('inf')
    elif bad == 'nan-timeout':
        kwargs['timeout'] = float('nan')
    else:
        kwargs['timeout'] = 181
    def forbidden(*args, **kwargs):
        raise AssertionError('invalid extraction launched')
    monkeypatch.setattr(subprocess, 'Popen', forbidden)
    with pytest.raises(ValueError, match='invalid subtitle extraction'):
        MediaStorageGuard().run_subtitle(source, **kwargs)


def test_queue_deadline_does_not_launch_process_or_poison_healthy_root(tmp_path, monkeypatch):
    import subprocess
    import threading
    import time

    from ab_monitor.media_storage import MediaStorageBusy
    source = tmp_path / 'video.mkv'
    guard = MediaStorageGuard()
    entered, release = threading.Event(), threading.Event()
    def busy():
        entered.set()
        assert release.wait(3)
    worker = threading.Thread(target=lambda: guard._run(source, ('occupied',), 3, busy))
    worker.start()
    assert entered.wait(1)
    calls = []
    monkeypatch.setattr(subprocess, 'Popen', lambda *a, **k: calls.append(a))
    start = time.monotonic()
    try:
        with pytest.raises(MediaStorageBusy):
            guard.run_subtitle(source, index=2, format='srt', ffmpeg='controlled', timeout=0.05)
        assert time.monotonic() - start < 1 and not calls and not guard.check_blocked(source)
    finally:
        release.set()
        worker.join(2)
    assert not guard._inflight and not worker.is_alive()


def test_canceling_waiter_keeps_hung_producer_deadline_and_root_circuit(tmp_path):
    import threading
    import time

    from ab_monitor.jobs.execution import ExecutionCanceled
    source = tmp_path / 'source.mkv'
    guard = MediaStorageGuard(root_cooldown=5)
    entered, release, canceled = threading.Event(), threading.Event(), threading.Event()
    errors = []
    def check():
        if canceled.is_set():
            raise ExecutionCanceled('leave hung producer')
    def blocked():
        entered.set()
        assert release.wait(3)
    def wait():
        try:
            guard._run(source, ('subtitle-controlled-hang',), 0.1, blocked, check)
        except Exception as error:
            errors.append(error)
    worker = threading.Thread(target=wait)
    worker.start()
    try:
        assert entered.wait(1)
        canceled.set()
        worker.join(1)
        assert not worker.is_alive() and len(errors) == 1 and isinstance(errors[0], ExecutionCanceled)
        time.sleep(0.15)
        assert guard.check_blocked(source), 'canceling caller lost the still-running producer deadline'
    finally:
        release.set()
        worker.join(1)
    deadline = time.monotonic() + 1
    while guard._inflight and time.monotonic() < deadline:
        time.sleep(0.01)
    assert not guard._inflight and not guard.check_blocked(source)

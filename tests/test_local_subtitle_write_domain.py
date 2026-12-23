import io
import threading

import pytest
from ab_monitor.integrations.legacy import build_runtime
from ab_monitor.playback.subtitles import SubtitleService
from runtime_test_support import jobs_for
from test_metadata_callers import config_for


def test_current_real_runtime_concurrent_same_name_uploads_keep_both_contents(tmp_path, monkeypatch):
    rt = build_runtime(config_for(tmp_path), compatibility=False)
    root = tmp_path / 'media'
    root.mkdir()
    source = root / 'Demo S01E01.mkv'
    source.write_bytes(b'preserve-media')
    from ab_monitor.playback import subtitles as owner_module
    payload = {'episode': 1, 'file': {'path': source, 'name': source.name}, 'item': {'id': 8}}
    assert not hasattr(rt, '_monitor')
    rt.subtitles.video = lambda *args: payload
    rt.subtitles.ensure_media_file_path = lambda p: p
    rt.subtitles.embedded_streams = lambda p: []
    barrier = threading.Barrier(2)
    original = owner_module.subtitle_data_to_vtt

    def convert(data, suffix):
        value = original(data, suffix)
        barrier.wait(5)
        return value

    monkeypatch.setattr(owner_module, 'subtitle_data_to_vtt', convert)
    values, errors = [], []
    def upload(text):
        data = ('1\n00:00:01,000 --> 00:00:02,000\n' + text + '\n').encode()
        try:
            values.append(rt.subtitles.upload_subtitle_payload(8, 1, 0, 'user.srt', len(data), io.BytesIO(data)))
        except Exception as error:
            errors.append(error)
    threads = [threading.Thread(target=upload, args=(v,)) for v in ['first-controlled', 'second-controlled']]
    try:
        for worker in threads:
            worker.start()
        for worker in threads:
            worker.join(10)
        assert not any(worker.is_alive() for worker in threads) and not errors, errors
        subtitles = list(root.glob('*.srt'))
        assert len(values) == 2 and len(subtitles) == 2
        assert {row['subtitle']['id'] for row in values}.__len__() == 2
        assert any('first-controlled' in path.read_text() for path in subtitles)
        assert any('second-controlled' in path.read_text() for path in subtitles)
        assert source.read_bytes() == b'preserve-media'
    finally:
        barrier.abort()
        for worker in threads:
            worker.join(10)
        rt.close()


def test_new_service_has_three_local_subtitle_mutation_owners():
    for name in ['unique_media_subtitle_target', 'upload_subtitle_payload', 'delete_subtitle_payload']:
        assert callable(getattr(SubtitleService, name, None)), name


def test_mutation_gate_rejects_old_calls_in_composition(tmp_path):
    import runpy
    from pathlib import Path
    root = Path(__file__).resolve().parents[1]
    checker = runpy.run_path(str(root / 'tools/check_legacy_boundaries.py'))
    target = tmp_path / 'backend/ab_monitor/integrations/legacy.py'
    target.parent.mkdir(parents=True)
    for expression in ['rt.subtitles.upload_subtitle_payload(1,2,0,name,size,stream)',
                       "f = monitor.unique_media_subtitle_target\nf(path, name)",
                       "getattr(monitor, 'delete_subtitle_payload')(1,2,0,key)"]:
        target.write_text(expression)
        assert checker['main'](['--root', str(tmp_path)]) == 1


def test_nine_actual_original_upload_and_delete_observations(tmp_path):
    import json
    from pathlib import Path

    from local_subtitle_mutation_parity_scenarios import observations
    expected = json.loads((Path(__file__).parent / 'fixtures/local_subtitle_mutation_original.json').read_text())
    assert len(expected) == 9
    actual = observations(tmp_path)
    for left, right in zip(actual, expected, strict=True):
        assert left == right, {k: (left.get(k), right.get(k)) for k in left.keys() | right.keys() if left.get(k) != right.get(k)}


@pytest.mark.parametrize('interruption', ['cancel', 'reclaim'])
@pytest.mark.parametrize('outcome', ['data', 'error'])
def test_sqlite_interrupted_stream_cannot_publish_or_enter_phase(tmp_path, interruption, outcome):
    import time

    from ab_monitor.capabilities.external import external_execution
    from ab_monitor.jobs import JobActor, JobSubmission
    from ab_monitor.jobs.execution import ExecutionCanceled, ExecutionLost
    from ab_monitor.playback.subtitle_mutations import subtitle_write_authorization
    rt = build_runtime(config_for(tmp_path), compatibility=False)
    root = tmp_path / 'media'
    root.mkdir()
    source = root / 'video.mkv'
    source.write_bytes(b'preserve-media')
    owner = rt.subtitles
    owner.video = lambda *a: {'episode': 1, 'file': {'path': source, 'name': source.name}}
    owner.ensure_media_file_path, owner.embedded_streams = lambda p: p, lambda p: []
    jobs, actor = jobs_for(rt), JobActor(user_id='owner')
    identifier = jobs.submit(JobSubmission(job_type='agent_search', title='subtitle', actor=actor)).job['id']
    claim = jobs.claim(identifier)
    context = jobs.execution_context(identifier, claim.token)
    entered, release = threading.Event(), threading.Event()
    errors, values, phases = [], [], []
    data = b'1\n00:00:01,000 --> 00:00:02,000\ncontrolled\n'
    class Input:
        def read(self, count):
            entered.set()
            assert release.wait(5)
            if outcome == 'error':
                raise OSError('controlled late read failure')
            return data[:count]
    def execute():
        try:
            with external_execution(context.checkpoint, context.commit), subtitle_write_authorization(lambda: phases.append('phase')):
                values.append(owner.upload_subtitle_payload(8, 1, 0, 'user.srt', len(data), Input()))
        except Exception as error:
            errors.append(error)
    worker = threading.Thread(target=execute)
    worker.start()
    try:
        assert entered.wait(2)
        start = time.monotonic()
        for _ in range(100):
            assert jobs.get(identifier)['status'] == 'running'
        assert time.monotonic() - start < 5
        if interruption == 'cancel':
            jobs.job_action({'job_id': identifier, 'action': 'cancel'}, actor)
        else:
            jobs.recover_after_restart(requeue=True)
            assert jobs.claim(identifier).ok
    finally:
        release.set()
        worker.join(5)
    try:
        assert not worker.is_alive() and not values and not phases
        assert len(errors) == 1 and isinstance(errors[0], ExecutionCanceled if interruption == 'cancel' else ExecutionLost)
        assert not list(root.glob('*.srt')) and not list(root.glob('*.stage'))
        assert source.read_bytes() == b'preserve-media'
    finally:
        rt.close()


def test_scope_without_explicit_phase_fails_before_target_publication(tmp_path):
    from ab_monitor.capabilities.external import ContextExternalExecution, external_execution
    from ab_monitor.playback.subtitle_mutations import GuardedSubtitleWrites
    root = tmp_path / 'media'
    root.mkdir()
    writes = GuardedSubtitleWrites()
    execution = ContextExternalExecution()
    with external_execution(lambda: None):
        stage = writes.stage(root, b'controlled', '.srt', execution=execution)
        try:
            from ab_monitor.playback.subtitle_mutations import authorize_subtitle_write
            with pytest.raises(RuntimeError, match='requires a write phase'):
                writes.publish_new(stage, root / 'new.srt', execution=execution, authorize=authorize_subtitle_write)
        finally:
            writes.discard(stage)
    assert not list(root.glob('*.srt')) and not list(root.glob('*.stage'))


@pytest.mark.parametrize("interruption", ["cancel", "reclaim"])
def test_private_stage_is_not_a_queryable_subtitle_and_cancel_cleans_after_io(tmp_path, monkeypatch, interruption):
    import time
    from pathlib import Path

    from ab_monitor.capabilities.external import external_execution
    from ab_monitor.jobs import JobActor, JobSubmission
    from ab_monitor.jobs.execution import ExecutionCanceled, ExecutionLost
    from ab_monitor.playback.subtitle_mutations import subtitle_write_authorization
    rt = build_runtime(config_for(tmp_path), compatibility=False)
    root = tmp_path / 'media'
    root.mkdir()
    source = root / 'video.mkv'
    source.write_bytes(b'preserve-media')
    owner = rt.subtitles
    owner.video = lambda *a: {'episode': 1, 'file': {'path': source, 'name': source.name}}
    owner.ensure_media_file_path, owner.embedded_streams = lambda p: p, lambda p: []
    jobs, actor = jobs_for(rt), JobActor(user_id='owner')
    identifier = jobs.submit(JobSubmission(job_type='agent_search', title='subtitle', actor=actor)).job['id']
    claim = jobs.claim(identifier)
    context = jobs.execution_context(identifier, claim.token)
    entered, release = threading.Event(), threading.Event()
    errors, values, phases = [], [], []
    original = Path.open
    class Handle:
        def __init__(self, handle):
            self.handle = handle
        def __enter__(self):
            return self
        def __exit__(self, *args):
            self.handle.close()
        def fileno(self):
            return self.handle.fileno()
        def flush(self):
            return self.handle.flush()
        def write(self, data):
            entered.set()
            assert release.wait(5)
            return self.handle.write(data)
    def opening(path, *args, **kwargs):
        value = original(path, *args, **kwargs)
        return Handle(value) if path.suffix == '.stage' else value
    monkeypatch.setattr(Path, 'open', opening)
    data = b'1\n00:00:01,000 --> 00:00:02,000\ncontrolled\n'
    def execute():
        try:
            with external_execution(context.checkpoint, context.commit), subtitle_write_authorization(lambda: phases.append('phase')):
                values.append(owner.upload_subtitle_payload(8, 1, 0, 'user.srt', len(data), io.BytesIO(data)))
        except Exception as error:
            errors.append(error)
    worker = threading.Thread(target=execute)
    worker.start()
    try:
        assert entered.wait(2)
        assert list(root.glob('*.stage')) and owner.subtitle_payload(8, 1)['subtitles'] == []
        for _ in range(100):
            assert jobs.get(identifier)['status'] == 'running'
        if interruption == 'cancel':
            jobs.job_action({'job_id': identifier, 'action': 'cancel'}, actor)
        else:
            jobs.recover_after_restart(requeue=True)
            assert jobs.claim(identifier).ok
        worker.join(2)
        assert not worker.is_alive() and not values and not phases
        assert len(errors) == 1 and isinstance(errors[0], ExecutionCanceled if interruption == 'cancel' else ExecutionLost)
    finally:
        release.set()
        worker.join(5)
    try:
        limit = time.monotonic() + 3
        while list(root.glob('*.stage')) and time.monotonic() < limit:
            time.sleep(.01)
        assert not list(root.glob('*.stage')) and not list(root.glob('*.srt'))
        assert source.read_bytes() == b'preserve-media'
    finally:
        rt.close()


@pytest.mark.parametrize('interrupt_after_grant', ['cancel', 'reclaim'])
def test_actual_granted_phase_never_holds_sqlite_during_publication(tmp_path, monkeypatch, interrupt_after_grant):
    import time

    from ab_monitor.capabilities.external import external_execution
    from ab_monitor.jobs import JobActor, JobSubmission
    from ab_monitor.jobs.execution import ExecutionLost
    from ab_monitor.playback import subtitle_mutations as mutations
    rt = build_runtime(config_for(tmp_path), compatibility=False)
    root = tmp_path / 'media'
    root.mkdir()
    source = root / 'video.mkv'
    source.write_bytes(b'preserve-media')
    owner = rt.subtitles
    owner.video = lambda *a: {'episode': 1, 'file': {'path': source, 'name': source.name}}
    owner.ensure_media_file_path, owner.embedded_streams = lambda p: p, lambda p: []
    jobs, actor = jobs_for(rt), JobActor(user_id='owner')
    identifier = jobs.submit(JobSubmission(job_type='agent_search', title='subtitle', actor=actor)).job['id']
    claim = jobs.claim(identifier)
    context = jobs.execution_context(identifier, claim.token)
    entered, release = threading.Event(), threading.Event()
    values, errors, phases = [], [], []
    original = mutations.publish_exclusive
    def publish(stage, target):
        entered.set()
        assert release.wait(5)
        original(stage, target)
    monkeypatch.setattr(mutations, 'publish_exclusive', publish)
    def authorize():
        assert jobs.enter_uncancelable_phase(identifier, token=claim.token, reason='controlled subtitle publication')
        phases.append(identifier)
    data = b'1\n00:00:01,000 --> 00:00:02,000\ncontrolled\n'
    def execute():
        try:
            with external_execution(context.checkpoint, context.commit), mutations.subtitle_write_authorization(authorize):
                values.append(owner.upload_subtitle_payload(8, 1, 0, 'user.srt', len(data), io.BytesIO(data)))
        except Exception as error:
            errors.append(error)
    worker = threading.Thread(target=execute)
    worker.start()
    try:
        assert entered.wait(2) and phases == [identifier]
        start = time.monotonic()
        for _ in range(100):
            assert jobs.get(identifier)['cancelable'] is False
        assert time.monotonic() - start < 5
        if interrupt_after_grant == 'cancel':
            with pytest.raises(ValueError, match='controlled subtitle publication'):
                jobs.job_action({'job_id': identifier, 'action': 'cancel'}, actor)
        else:
            jobs.recover_after_restart(requeue=True)
            assert jobs.claim(identifier).ok
    finally:
        release.set()
        worker.join(5)
    try:
        assert not worker.is_alive()
        subtitles = list(root.glob('*.srt'))
        # The granted syscall may already have entered the kernel. Reclaim
        # fences its result, but never removes an accepted published subtitle.
        assert len(subtitles) == 1 and subtitles[0].read_bytes() == data
        assert source.read_bytes() == b'preserve-media' and not list(root.glob('*.stage'))
        if interrupt_after_grant == 'cancel':
            assert len(values) == 1 and not errors
        else:
            assert not values and len(errors) == 1 and isinstance(errors[0], ExecutionLost)
            assert jobs.get(identifier)['status'] == 'running'
    finally:
        rt.close()


def test_two_independent_processes_publish_same_name_without_old_core(tmp_path):
    import os
    import subprocess
    import sys
    from pathlib import Path
    backend = Path(__file__).resolve().parents[1] / 'backend'
    root = tmp_path / 'media'
    root.mkdir()
    source = root / 'video.mkv'
    source.write_bytes(b'preserve-media')
    script = '''
import sys,threading,io,time,os
from pathlib import Path
from types import SimpleNamespace
from ab_monitor.playback.subtitles import SubtitleService
root=Path(sys.argv[1]);text=sys.argv[3];source=root/'video.mkv'
owner=SubtitleService(configuration=lambda:SimpleNamespace(ffmpeg_path='unused'),cache=None,
 ensure_media_file_path=lambda p:p,extraction_lock=lambda key:threading.Lock(),timestamp=lambda:'',
 video=lambda *a:{'episode':1,'file':{'path':source,'name':source.name}},embedded_streams=lambda p:[])
original=owner.writes.publish_new;ready=False
marker=root/('ready-'+text)
def publish(stage,target,**kwargs):
 global ready
 if not ready:
  ready=True;marker.write_text('ready');deadline=time.monotonic()+8
  while len(list(root.glob('ready-*')))<2:
   assert time.monotonic()<deadline;time.sleep(.01)
 return original(stage,target,**kwargs)
owner.writes.publish_new=publish
data=('1\\n00:00:01,000 --> 00:00:02,000\\n'+text+'\\n').encode()
result=owner.upload_subtitle_payload(8,1,0,'user.srt',len(data),io.BytesIO(data))
assert result['ok'] and source.read_bytes()==b'preserve-media'
assert not any('ab_bangumi_monitor' in n or 'ab_monitor_legacy_core' in n for n in sys.modules)
assert Path(sys.modules['ab_monitor.playback.subtitle_mutations'].__file__).resolve().is_relative_to(Path(sys.argv[2]))
print(result['subtitle']['id'])
'''
    children = [subprocess.Popen([sys.executable, '-c', script, str(root), str(backend), text],
        env={**os.environ, 'PYTHONPATH': str(backend)}, stdout=subprocess.PIPE, stderr=subprocess.PIPE, text=True)
        for text in ['first-process', 'second-process']]
    results = []
    try:
        for child in children:
            stdout, stderr = child.communicate(timeout=20)
            assert child.returncode == 0, stderr
            results.append(stdout.strip())
    finally:
        for child in children:
            if child.poll() is None:
                child.kill()
            child.wait()
    assert len(set(results)) == 2
    subtitles = list(root.glob('*.srt'))
    assert len(subtitles) == 2 and not list(root.glob('*.stage'))
    assert {p.read_text().splitlines()[-1] for p in subtitles} == {'first-process', 'second-process'}
    assert source.read_bytes() == b'preserve-media'


def test_guarded_delete_rechecks_identity_and_only_unlinks_inside_alias(tmp_path):
    from ab_monitor.capabilities.external import ContextExternalExecution
    from ab_monitor.playback.subtitle_mutations import GuardedSubtitleWrites
    root = tmp_path.resolve()
    execution, writes = ContextExternalExecution(), GuardedSubtitleWrites()
    local = root / 'local.srt'
    local.write_bytes(b'preserve-local')
    alias = root / 'alias.srt'
    alias.symlink_to(local)
    identity = writes.identity(alias, execution=execution)
    phases = []
    writes.remove_local(alias, root, identity, execution=execution, authorize=lambda: phases.append('alias'))
    assert local.read_bytes() == b'preserve-local' and not alias.is_symlink() and phases == ['alias']
    identity = writes.identity(local, execution=execution)
    replacement = root / 'replacement.srt'
    replacement.write_bytes(b'preserve-new-leaf')
    replacement.replace(local)
    with pytest.raises(ValueError, match='已改变'):
        writes.remove_local(local, root, identity, execution=execution, authorize=lambda: phases.append('changed'))
    assert phases == ['alias'] and local.read_bytes() == b'preserve-new-leaf'
    outside = root.parent / (root.name + '-outside.srt')
    outside.write_bytes(b'preserve-private')
    try:
        alias.symlink_to(outside)
        identity = writes.identity(alias, execution=execution)
        with pytest.raises(ValueError):
            writes.remove_local(alias, root, identity, execution=execution, authorize=lambda: phases.append('outside'))
        assert alias.is_symlink() and outside.read_bytes() == b'preserve-private' and phases == ['alias']
    finally:
        outside.unlink()


def test_changed_owned_stage_does_not_publish_or_delete_foreign_replacement(tmp_path):
    from ab_monitor.capabilities.external import ContextExternalExecution
    from ab_monitor.playback.subtitle_mutations import GuardedSubtitleWrites
    root = tmp_path.resolve()
    execution, writes = ContextExternalExecution(), GuardedSubtitleWrites()
    stage = writes.stage(root, b'owned', '.srt', execution=execution)
    replacement = root / 'foreign.tmp'
    replacement.write_bytes(b'preserve-foreign')
    replacement.replace(stage.path)
    phases = []
    with pytest.raises(ValueError, match='已改变'):
        writes.publish_new(stage, root / 'new.srt', execution=execution, authorize=lambda: phases.append('phase'))
    writes.discard(stage)
    assert not phases and not (root / 'new.srt').exists() and stage.path.read_bytes() == b'preserve-foreign'


@pytest.mark.parametrize('name', ['unique_media_subtitle_target', 'upload_subtitle_payload', 'delete_subtitle_payload'])
def test_gate_detects_missing_mutation_facade(tmp_path, name):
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


@pytest.mark.parametrize('expression', [
    "from operator import attrgetter\nattrgetter('upload_subtitle_payload')(monitor)",
    "class Escape(legacy.Monitor):\n    def delete_subtitle_payload(self,*a):\n        return {}",
    "reader = monitor\nf = getattr(reader, 'unique_media_subtitle_target')",
])
def test_gate_detects_mutation_reflection_and_subclass(tmp_path, expression):
    import runpy
    from pathlib import Path
    checker = runpy.run_path(str(Path(__file__).resolve().parents[1] / 'tools/check_legacy_boundaries.py'))
    target = tmp_path / 'backend/ab_monitor/integrations/legacy.py'
    target.parent.mkdir(parents=True)
    target.write_text(expression)
    assert checker['main'](['--root', str(tmp_path)]) == 1


def test_shared_writer_preserves_two_thread_phase_and_execution_contexts(tmp_path, monkeypatch):
    from ab_monitor.capabilities.external import external_execution
    from ab_monitor.jobs import JobActor, JobSubmission
    from ab_monitor.jobs.execution import ExecutionCanceled
    from ab_monitor.playback.subtitle_mutations import subtitle_write_authorization
    rt = build_runtime(config_for(tmp_path), compatibility=False)
    root = tmp_path / 'media'
    root.mkdir()
    source = root / 'video.mkv'
    source.write_bytes(b'preserve-media')
    owner = rt.subtitles
    owner.video = lambda *a: {'episode': 1, 'file': {'path': source, 'name': source.name}}
    owner.ensure_media_file_path, owner.embedded_streams = lambda p: p, lambda p: []
    jobs, actor = jobs_for(rt), JobActor(user_id='owner')
    contexts, identifiers, claims = {}, {}, {}
    for name in ['first', 'second']:
        identifiers[name] = jobs.submit(JobSubmission(job_type='agent_search', title=name, actor=actor)).job['id']
        claims[name] = jobs.claim(identifiers[name])
        contexts[name] = jobs.execution_context(identifiers[name], claims[name].token)
    barrier, canceled = threading.Barrier(2), threading.Event()
    original = owner.writes.publish_new
    def publish(stage, target, **kwargs):
        leader = barrier.wait(5)
        if leader == 0:
            jobs.job_action({'job_id': identifiers['first'], 'action': 'cancel'}, actor)
            canceled.set()
        assert canceled.wait(5)
        return original(stage, target, **kwargs)
    monkeypatch.setattr(owner.writes, 'publish_new', publish)
    phases, values, errors = [], {}, {}
    def execute(name):
        context = contexts[name]
        def authorize():
            assert jobs.enter_uncancelable_phase(identifiers[name], token=claims[name].token, reason=name)
            phases.append(name)
        data = ('1\n00:00:01,000 --> 00:00:02,000\n' + name + '\n').encode()
        try:
            with external_execution(context.checkpoint, context.commit), subtitle_write_authorization(authorize):
                values[name] = owner.upload_subtitle_payload(8, 1, 0, name+'.srt', len(data), io.BytesIO(data))
        except Exception as error:
            errors[name] = error
    workers = [threading.Thread(target=execute, args=(name,)) for name in ['first', 'second']]
    try:
        for worker in workers:
            worker.start()
        for worker in workers:
            worker.join(10)
        assert not any(worker.is_alive() for worker in workers)
        assert list(values) == ['second'] and phases == ['second']
        assert isinstance(errors.get('first'), ExecutionCanceled) and 'second' not in errors
        subtitles = list(root.glob('*.srt'))
        assert len(subtitles) == 1 and subtitles[0].read_text().splitlines()[-1] == 'second'
        assert not list(root.glob('*.stage')) and source.read_bytes() == b'preserve-media'
    finally:
        barrier.abort()
        for worker in workers:
            worker.join(5)
        rt.close()


def test_upload_known_dangling_target_symlink_is_rejected_without_writing(tmp_path):
    from types import SimpleNamespace
    owner = SubtitleService(configuration=lambda: SimpleNamespace(ffmpeg_path='unused'), cache=None,
        ensure_media_file_path=lambda p: p, extraction_lock=lambda _: threading.Lock(), timestamp=lambda: '')
    root = tmp_path.resolve()
    source = root / 'video.mkv'
    source.write_bytes(b'preserve-media')
    owner.video = lambda *a: {'episode': 1, 'file': {'path': source, 'name': source.name}}
    alias = root / 'video.user.srt'
    alias.symlink_to(root / 'missing.srt')
    data = b'1\n00:00:01,000 --> 00:00:02,000\ncontrolled\n'
    with pytest.raises(ValueError, match='符号链接'):
        owner.upload_subtitle_payload(8, 1, 0, 'user.srt', len(data), io.BytesIO(data))
    assert alias.is_symlink() and not alias.exists() and not list(root.glob('*.stage'))
    assert source.read_bytes() == b'preserve-media'


@pytest.mark.parametrize('when', ['reading-body', 'authorization'])
def test_upload_refuses_replaced_video_before_publication(tmp_path, when):
    from types import SimpleNamespace

    root = tmp_path.resolve()
    video = root / 'TV E01.mkv'
    replacement = root / 'replacement.mkv'
    video.write_bytes(b'old media')
    replacement.write_bytes(b'new media')
    data = b'1\n00:00:01,000 --> 00:00:02,000\nuploaded subtitle\n'
    owner = SubtitleService(configuration=lambda: SimpleNamespace(ffmpeg_path='unused'), cache=None,
        ensure_media_file_path=lambda path: path, extraction_lock=lambda key: threading.Lock(), timestamp=lambda: '',
        video=lambda *args: {'episode': 1, 'file': {'path': video, 'name': video.name}},
        authorize_write=lambda: replacement.replace(video) if when == 'authorization' else None)

    class Stream(io.BytesIO):
        def read(self, size=-1):
            if when == 'reading-body':
                replacement.replace(video)
            return super().read(size)

    with pytest.raises(ValueError, match='片源已变化'):
        owner.upload_subtitle_payload(8, 1, 0, 'user.srt', len(data), Stream(data))
    assert video.read_bytes() == b'new media'
    assert not list(root.glob('*.srt'))
    assert not list(root.glob('*.stage'))


def test_shared_writer_read_flight_does_not_borrow_another_tasks_cancellation(tmp_path, monkeypatch):
    from ab_monitor.capabilities.external import ContextExternalExecution, external_execution
    from ab_monitor.jobs.execution import ExecutionCanceled
    from ab_monitor.playback import subtitle_mutations as mutations
    writes = mutations.GuardedSubtitleWrites()
    entered, release, canceled = threading.Event(), threading.Event(), threading.Event()
    original = mutations.os.access
    def access(*args, **kwargs):
        entered.set()
        assert release.wait(5)
        return original(*args, **kwargs)
    monkeypatch.setattr(mutations.os, 'access', access)
    values, errors = {}, {}
    def reader(name):
        def checkpoint():
            if name == 'first' and canceled.is_set():
                raise ExecutionCanceled('first canceled')
        try:
            with external_execution(checkpoint):
                values[name] = writes.writable(tmp_path.resolve(), execution=ContextExternalExecution())
        except Exception as error:
            errors[name] = error
    first = threading.Thread(target=reader, args=('first',))
    second = threading.Thread(target=reader, args=('second',))
    try:
        first.start()
        assert entered.wait(2)
        second.start()
        # Give the second caller enough time to join the existing storage flight.
        import time
        time.sleep(.1)
        canceled.set()
        first.join(2)
    finally:
        release.set()
        first.join(5)
        second.join(5)
    assert not first.is_alive() and not second.is_alive()
    assert isinstance(errors.get('first'), ExecutionCanceled)
    assert values.get('second') is True and 'second' not in errors


@pytest.mark.parametrize("operation", ["delete", "publish", "directory", "edit"])
def test_subtitle_mutation_rechecks_files_after_authorization(tmp_path, operation):
    from ab_monitor.capabilities.external import ContextExternalExecution
    from ab_monitor.playback.subtitle_mutations import GuardedSubtitleWrites

    root = (tmp_path / "media").resolve()
    root.mkdir()
    execution, writes = ContextExternalExecution(), GuardedSubtitleWrites()
    target = root / "existing.srt"
    target.write_bytes(b"original")
    identity = writes.identity(target, execution=execution)
    stage = writes.stage(root, b"owned", ".srt", execution=execution)
    replacement = tmp_path / "replacement"
    replacement.write_bytes(b"external")

    def authorize():
        if operation == "directory":
            root.rename(tmp_path / "moved")
            root.mkdir()
            (root / target.name).hardlink_to(tmp_path / "moved" / target.name)
        elif operation == "edit":
            target.write_bytes(b"external")
        else:
            replacement.replace(stage.path if operation == "publish" else target)

    with pytest.raises(ValueError, match=r"已改变|越界"):
        if operation == "publish":
            writes.publish_new(stage, root / "new.srt", execution=execution, authorize=authorize)
        else:
            writes.remove_local(target, root, identity, execution=execution, authorize=authorize)
    writes.discard(stage)
    if operation == "publish":
        assert stage.path.read_bytes() == b"external"
        assert not (root / "new.srt").exists()
    else:
        assert target.read_bytes() == (b"original" if operation == "directory" else b"external")


def test_subtitle_mutation_rejects_symlinked_lock_directory_inside_media_root(tmp_path):
    from ab_monitor.capabilities.external import ContextExternalExecution
    from ab_monitor.playback.subtitle_mutations import GuardedSubtitleWrites

    root = tmp_path.resolve()
    other = root / "other"
    other.mkdir()
    (root / ".ab-subtitle-locks").symlink_to(other, target_is_directory=True)
    target = root / "existing.srt"
    target.write_bytes(b"original")
    execution, writes = ContextExternalExecution(), GuardedSubtitleWrites()
    identity = writes.identity(target, execution=execution)
    with pytest.raises(ValueError, match="锁目录已改变"):
        writes.remove_local(target, root, identity, execution=execution, authorize=lambda: pytest.fail("authorization called"))
    assert target.read_bytes() == b"original"
    assert list(other.iterdir()) == []


def test_stale_subtitle_list_id_cannot_delete_a_same_name_replacement(tmp_path):
    from ab_monitor.playback.subtitle_rules import subtitle_public_id

    rt = build_runtime(config_for(tmp_path), compatibility=False)
    try:
        root = tmp_path / "media"
        root.mkdir()
        video = root / "Demo S01E01.mkv"
        video.write_bytes(b"video")
        path = root / "Demo S01E01.srt"
        path.write_bytes(b"original")
        rt.subtitles.video = lambda *_args: {"episode": 1, "file": {"path": video, "name": video.name}}
        rt.subtitles.ensure_media_file_path = lambda p: p
        rt.subtitles.embedded_streams = lambda p: []
        first = rt.subtitles.subtitle_payload(8, 1, 0)["subtitles"][0]["id"]

        replacement = root / "new.tmp"
        replacement.write_bytes(b"replacement")
        replacement.replace(path)
        with pytest.raises(FileNotFoundError):
            rt.subtitles.delete_subtitle_payload(8, 1, 0, first)
        assert path.read_bytes() == b"replacement"

        legacy = subtitle_public_id(path)
        assert rt.subtitles.resolve_subtitle_path(8, 1, 0, legacy) == path
        with pytest.raises(FileNotFoundError):
            rt.subtitles.delete_subtitle_payload(8, 1, 0, legacy)
        current = rt.subtitles.subtitle_payload(8, 1, 0)["subtitles"][0]["id"]
        assert current != first
        assert rt.subtitles.resolve_subtitle_path(8, 1, 0, current) == path
        alias = root / "Demo S01E01.alias.srt"
        alias.symlink_to(path)
        entries = rt.subtitles.subtitle_payload(8, 1, 0)["subtitles"]
        alias_id = next(row["id"] for row in entries if row["name"] == alias.name)
        assert alias_id != current
        rt.subtitles.delete_subtitle_payload(8, 1, 0, alias_id)
        assert not alias.is_symlink() and path.read_bytes() == b"replacement"
        rt.subtitles.delete_subtitle_payload(8, 1, 0, current)
        assert not path.exists()
    finally:
        rt.close()

from __future__ import annotations

import json
from pathlib import Path

import pytest
from runtime_test_support import graph_for


def test_13_actual_original_status_write_observations(tmp_path):
    import hashlib
    import stat

    from ab_monitor.playback.transcode_status_writes import GuardedTranscodeStatusWrites

    fixture = Path(__file__).parent / 'fixtures/transcode_status_write_original.json'
    assert hashlib.sha256(fixture.read_bytes()).hexdigest() == 'c3132433d99e483d8d0bad4697242182b52b4eed4cb6c5ff75ac5b2ee1cc1c6b'
    cache = tmp_path / 'cache'
    writer = GuardedTranscodeStatusWrites()
    rows = []
    cases = [('empty', {}), ('unicode', {'name':'中文字幕','extra':{'未知':[1,None,False]}}),
        ('running', {'status':'running','pid':23,'pgid':23,'source':{'start_time':120,'duration':1440},'ready':False}),
        ('queued', {'status':'queued','queue_reason':'槽位已满','updated_at':'fixed'}),
        ('failed', {'status':'failed','error':'controlled','log_tail':'same'}),
        ('array', [1,2]), ('nonfinite', {'number':float('nan')}), ('not-json', {'object':object()})]
    for case, value in cases:
        key = 'a'*64
        path = cache / key / 'status.json'
        path.parent.mkdir(parents=True,exist_ok=True)
        path.write_text('original state preserved')
        row = {'case':case}
        try:
            writer.write(cache,key,value)
            row['value'] = None
        except Exception as error:
            row['error'] = {'type':type(error).__name__,'message':str(error)}
        row['bytes'] = path.read_bytes().decode('utf8')
        row['mode'] = stat.S_IMODE(path.stat().st_mode)
        row['private_stages'] = len([p for p in path.parent.iterdir() if p != path])
        rows.append(row)
    for key in ('','../bad','a'*63,'g'*64):
        with pytest.raises(ValueError) as captured:
            writer.write(cache,key,{})
        rows.append({'case':'invalid-'+key,'error':{'type':'ValueError','message':str(captured.value)}})
    outside = tmp_path / 'outside'
    outside.mkdir()
    (cache / ('b'*64)).symlink_to(outside,target_is_directory=True)
    with pytest.raises(ValueError) as captured:
        writer.write(cache,'b'*64,{})
    rows.append({'case':'outside-directory','error':{'type':'ValueError','message':str(captured.value)}})
    # The recorded creation mode reflects umask 022. Compare publication with
    # an independent regular-file creation under the local (possibly 077) mask.
    probe = tmp_path / 'new-file'
    probe.write_text('mode probe')
    expected = json.loads(fixture.read_text())
    for record in expected:
        if 'mode' in record:
            assert record['mode'] == 0o644
            record['mode'] = stat.S_IMODE(probe.stat().st_mode)
    assert rows == expected


def test_native_status_publication_preserves_json_bytes_and_source(tmp_path):
    import stat

    from ab_monitor.persistence.files import atomic_write_json
    from ab_monitor.playback.transcode_status_writes import GuardedTranscodeStatusWrites
    root = tmp_path / 'cache'
    source = tmp_path / 'source.mkv'
    source.write_bytes(b'preserved media')
    value = {'ok': True, 'key': 'a' * 64, 'extra': {'未知': ['keep']}, 'status':'running'}
    GuardedTranscodeStatusWrites().write(root, 'a' * 64, value)
    path = root / ('a' * 64) / 'status.json'
    assert path.read_bytes() == json.dumps(value, ensure_ascii=False, indent=2).encode('utf-8')
    assert source.read_bytes() == b'preserved media'
    assert not list(path.parent.glob('.transcode-status-*.tmp'))
    comparison = tmp_path / 'original-atomic.json'
    atomic_write_json(comparison, value)
    assert stat.S_IMODE(path.stat().st_mode) == stat.S_IMODE(comparison.stat().st_mode)


def test_phase_directory_swap_cannot_publish_to_moved_or_replacement_directory(tmp_path):
    from ab_monitor.playback.transcode_status_writes import GuardedTranscodeStatusWrites
    root = tmp_path / 'cache'
    directory = root / ('a'*64)
    directory.mkdir(parents=True)
    (directory / 'status.json').write_text('original state preserved')
    moved = tmp_path / 'moved'
    def authorize():
        directory.rename(moved)
        directory.mkdir()
        (directory / 'status.json').write_text('replacement state preserved')
    with pytest.raises(ValueError, match='目录'):
        GuardedTranscodeStatusWrites().write(root,'a'*64,{},authorize=authorize)
    assert (moved / 'status.json').read_text() == 'original state preserved'
    assert (directory / 'status.json').read_text() == 'replacement state preserved'
    assert not list(moved.glob('.transcode-status-*.tmp'))


@pytest.mark.parametrize('key', ('', '../bad', 'a'*63, 'g'*64))
def test_native_status_publication_rejects_invalid_keys_without_touching_files(tmp_path, key):
    from ab_monitor.playback.transcode_status_writes import GuardedTranscodeStatusWrites
    with pytest.raises(ValueError, match='key'):
        GuardedTranscodeStatusWrites().write(tmp_path / 'cache', key, {})
    assert not (tmp_path / 'cache').exists()


def test_native_status_publication_cannot_write_through_outside_session_alias(tmp_path):
    from ab_monitor.playback.transcode_status_writes import GuardedTranscodeStatusWrites
    root, outside = tmp_path / 'cache', tmp_path / 'outside'
    root.mkdir()
    outside.mkdir()
    (outside / 'status.json').write_text('foreign preserved')
    (root / ('a'*64)).symlink_to(outside, target_is_directory=True)
    with pytest.raises(ValueError, match='目录'):
        GuardedTranscodeStatusWrites().write(root, 'a'*64, {'status':'running'})
    assert (outside / 'status.json').read_text() == 'foreign preserved'


def test_scoped_status_publication_requires_explicit_phase_and_never_runs_task_commit_for_nas(tmp_path):
    from ab_monitor.capabilities.external import external_execution
    from ab_monitor.playback.transcode_status_writes import GuardedTranscodeStatusWrites
    commits = []
    with external_execution(lambda: None, lambda callback: commits.append(callback)), pytest.raises(RuntimeError, match='phase'):
        GuardedTranscodeStatusWrites().write(tmp_path / 'cache', 'a'*64, {'status':'running'})
    assert not commits and not (tmp_path / 'cache' / ('a'*64) / 'status.json').exists()


@pytest.mark.parametrize('outcome', ('value','error'))
def test_cancellation_after_status_stage_fsync_cannot_replace_published_state(tmp_path, monkeypatch, outcome):
    import os

    from ab_monitor.capabilities.external import external_execution
    from ab_monitor.jobs.execution import ExecutionCanceled
    from ab_monitor.playback.transcode_status_writes import GuardedTranscodeStatusWrites
    root = tmp_path / 'cache'
    path = root / ('a'*64) / 'status.json'
    path.parent.mkdir(parents=True)
    path.write_text('original state preserved')
    canceled = False
    original = os.fsync
    def synced(fd):
        nonlocal canceled
        original(fd)
        canceled = True
        if outcome == 'error':
            raise OSError('controlled late fsync')
    monkeypatch.setattr(os,'fsync',synced)
    def check():
        if canceled:
            raise ExecutionCanceled('controlled status write canceled')
    phases = []
    with external_execution(check):
        with pytest.raises(ExecutionCanceled):
            GuardedTranscodeStatusWrites().write(root,'a'*64,{},authorize=lambda: phases.append('phase'))
        canceled = False
    assert not phases and path.read_text() == 'original state preserved'
    assert not list(path.parent.glob('.transcode-status-*.tmp'))


@pytest.mark.parametrize('stage', ('fsync', 'authorize'))
@pytest.mark.parametrize('signal', ('cancel','reclaim'))
@pytest.mark.parametrize('outcome', ('value','error'))
def test_actual_sqlite_status_write_late_io_cannot_publish_or_block_task_queries(tmp_path, monkeypatch, stage, signal, outcome):
    import os
    import threading
    import time

    from ab_monitor.capabilities.external import external_execution
    from ab_monitor.jobs import BackgroundJobService, JobActor, JobSubmission, SqliteJobStore
    from ab_monitor.jobs.execution import ExecutionCanceled, ExecutionLost
    from ab_monitor.media_storage import MediaStorageGuard
    from ab_monitor.playback.transcode_status_writes import GuardedTranscodeStatusWrites
    from ab_monitor.repositories.state import StateRepository

    repository = StateRepository(tmp_path / 'state.db')
    repository.initialize()
    jobs = BackgroundJobService(SqliteJobStore(repository, tmp_path / 'jobs.lock'))
    actor = JobActor(user_id='owner')
    identifier = jobs.submit(JobSubmission(job_type='agent_search', title='state publication', actor=actor)).job['id']
    claim = jobs.claim(identifier)
    context = jobs.execution_context(identifier, claim.token)
    root = tmp_path / 'cache'
    path = root / ('a'*64) / 'status.json'
    path.parent.mkdir(parents=True)
    path.write_text('original state preserved')
    source = tmp_path / 'source.mkv'
    source.write_bytes(b'source preserved')
    entered, release = threading.Event(), threading.Event()
    phases, values, errors, commits = [], [], [], []
    def block():
        entered.set()
        assert release.wait(5)
        if outcome == 'error':
            raise OSError('controlled late ' + stage)
    original = os.fsync
    def fsync(fd):
        if stage == 'fsync':
            block()
        return original(fd)
    monkeypatch.setattr(os,'fsync',fsync)
    def authorize():
        if stage == 'authorize':
            block()
        context.checkpoint()
        result = jobs.enter_uncancelable_phase(identifier, token=claim.token, reason='transcode state publication')
        assert result.ok
        phases.append('published phase')
    guard = MediaStorageGuard()
    writer = GuardedTranscodeStatusWrites(guard=guard)
    def commit(callback):
        commits.append('SQLite commit callback')
        return context.commit(callback)
    def execute():
        try:
            with external_execution(context.checkpoint, commit):
                writer.write(root,'a'*64,{'status':'running'},authorize=authorize)
                values.append('published')
        except Exception as error:
            errors.append(error)
    thread = threading.Thread(target=execute)
    thread.start()
    try:
        assert entered.wait(3)
        started = time.monotonic()
        for _ in range(100):
            assert jobs.get(identifier)['status'] == 'running'
        assert time.monotonic() - started < 5
        if signal == 'cancel':
            jobs.job_action({'job_id':identifier,'action':'cancel'},actor)
        else:
            jobs.recover_after_restart(requeue=True)
            assert jobs.claim(identifier).ok
    finally:
        release.set()
        thread.join(5)
        # A canceled waiter may leave before its owned producer closes its FD.
        deadline = time.monotonic() + 3
        while guard._inflight and time.monotonic() < deadline:
            time.sleep(.01)
        repository.engine.dispose()
    assert not thread.is_alive() and not guard._inflight
    assert not phases and not values and not commits
    assert len(errors) == 1 and isinstance(errors[0], ExecutionCanceled if signal == 'cancel' else ExecutionLost)
    assert path.read_text() == 'original state preserved' and source.read_bytes() == b'source preserved'
    assert not list(path.parent.glob('.transcode-status-*.tmp'))


def test_two_real_processes_publish_complete_status_without_colliding_private_stages(tmp_path):
    import os
    import subprocess
    import sys

    root = Path(__file__).resolve().parents[1]
    cache = tmp_path / 'cache'
    key = 'a'*64
    code = '''import json,sys
from pathlib import Path
from ab_monitor.playback import transcode_status_writes as domain
root=Path(sys.argv[1]).resolve();assert Path(domain.__file__).resolve().is_relative_to(root/'backend')
cache=Path(sys.argv[2]);owner=sys.argv[3];writer=domain.GuardedTranscodeStatusWrites()
for n in range(20):writer.write(cache,'a'*64,{'owner':owner,'iteration':n,'data':owner*20000})
print('complete '+owner)'''
    env = dict(os.environ,PYTHONPATH=str(root/'backend'))
    processes = [subprocess.Popen([sys.executable,'-c',code,str(root),str(cache),owner],
        env=env,stdout=subprocess.PIPE,stderr=subprocess.PIPE,text=True) for owner in ('A','B')]
    try:
        for process, owner in zip(processes,('A','B'),strict=True):
            output,error = process.communicate(timeout=15)
            assert process.returncode == 0 and 'complete '+owner in output,error
    finally:
        for process in processes:
            if process.poll() is None:
                process.kill()
                process.wait(timeout=5)
    result = json.loads((cache/key/'status.json').read_text())
    assert result['owner'] in ('A','B') and result['iteration'] == 19
    assert result['data'] == result['owner']*20000
    assert not list((cache/key).glob('.transcode-status-*.tmp'))


def test_publication_contexts_for_same_key_never_export_cancellation_to_next_writer(tmp_path, monkeypatch):
    import os
    import threading
    import time

    from ab_monitor.capabilities.external import external_execution
    from ab_monitor.jobs.execution import ExecutionCanceled
    from ab_monitor.media_storage import MediaStorageGuard
    from ab_monitor.playback.transcode_status_writes import GuardedTranscodeStatusWrites

    guard = MediaStorageGuard()
    writer = GuardedTranscodeStatusWrites(guard=guard)
    cache = tmp_path/'cache'
    entered,release,canceled = threading.Event(),threading.Event(),threading.Event()
    original = os.fsync
    calls,errors,values,phases = [],[],[],[]
    def fsync(fd):
        calls.append(fd)
        if len(calls) == 1:
            entered.set()
            assert release.wait(5)
        return original(fd)
    monkeypatch.setattr(os,'fsync',fsync)
    def checkpoint():
        if canceled.is_set():
            raise ExecutionCanceled('controlled first writer')
    def first():
        try:
            with external_execution(checkpoint):
                writer.write(cache,'a'*64,{'owner':'first'},authorize=lambda: phases.append('first'))
                values.append('first')
        except Exception as error:
            errors.append(error)
    def second():
        writer.write(cache,'a'*64,{'owner':'second'},authorize=lambda: phases.append('second'))
        values.append('second')
    one,two = threading.Thread(target=first),threading.Thread(target=second)
    one.start()
    try:
        assert entered.wait(3)
        two.start()
        canceled.set()
        one.join(1)
        assert not one.is_alive()
    finally:
        release.set()
        one.join(5)
        if two.ident is not None:
            two.join(5)
        deadline = time.monotonic()+2
        while guard._inflight and time.monotonic()<deadline:
            time.sleep(.01)
    assert not two.is_alive() and not guard._inflight
    assert values == ['second'] and phases == ['second']
    assert len(errors) == 1 and isinstance(errors[0],ExecutionCanceled)
    assert json.loads((cache/('a'*64)/'status.json').read_text()) == {'owner':'second'}


def test_timed_out_owned_stage_keeps_original_state_and_cleans_after_late_fsync(tmp_path,monkeypatch):
    import os
    import threading
    import time

    from ab_monitor.media_storage import MediaStorageGuard, MediaStorageHang
    from ab_monitor.playback.transcode_status_writes import GuardedTranscodeStatusWrites

    guard = MediaStorageGuard(root_cooldown=30)
    writer = GuardedTranscodeStatusWrites(guard=guard,timeout=.06)
    cache = tmp_path/'cache'
    path = cache/('a'*64)/'status.json'
    path.parent.mkdir(parents=True)
    path.write_text('original state preserved')
    release = threading.Event()
    original = os.fsync
    def fsync(fd):
        assert release.wait(3)
        return original(fd)
    monkeypatch.setattr(os,'fsync',fsync)
    phases = []
    start = time.monotonic()
    try:
        with pytest.raises(MediaStorageHang):
            writer.write(cache,'a'*64,{},authorize=lambda:phases.append('phase'))
        assert time.monotonic()-start<1 and guard.check_blocked(path)
    finally:
        release.set()
    deadline = time.monotonic()+2
    while guard._inflight and time.monotonic()<deadline:
        time.sleep(.01)
    assert not guard._inflight and not phases
    assert path.read_text() == 'original state preserved'
    assert not list(path.parent.glob('.transcode-status-*.tmp'))


def test_independent_child_publication_imports_current_source_without_legacy(tmp_path):
    import os
    import subprocess
    import sys

    root = Path(__file__).resolve().parents[1]
    code = '''import importlib.abc,json,sys
from pathlib import Path
root=Path(sys.argv[1]).resolve();cache=Path(sys.argv[2])
class BlockLegacy(importlib.abc.MetaPathFinder):
 def find_spec(self,fullname,path=None,target=None):
  if fullname in {'ab_bangumi_monitor','ab_monitor_legacy_core'}:raise AssertionError(fullname)
sys.meta_path.insert(0,BlockLegacy())
from ab_monitor.playback import transcode_status_writes as domain
assert Path(domain.__file__).resolve().is_relative_to(root/'backend')
domain.GuardedTranscodeStatusWrites().write(cache,'a'*64,{'status':'queued','extra':'retained'})
assert json.loads((cache/('a'*64)/'status.json').read_text())=={'status':'queued','extra':'retained'}
assert not any(n in sys.modules for n in ('ab_bangumi_monitor','ab_monitor_legacy_core'))
print('current independent state writer')'''
    result = subprocess.run([sys.executable,'-c',code,str(root),str(tmp_path/'cache')],
        env=dict(os.environ,PYTHONPATH=str(root/'backend')),cwd=tmp_path,capture_output=True,text=True,timeout=10)
    assert result.returncode == 0 and 'current independent state writer' in result.stdout,result.stderr


def test_actual_runtime_fixed_status_write_port_binds_new_session_owner(tmp_path):
    from ab_monitor.integrations.legacy import build_runtime
    from test_metadata_callers import config_for

    runtime = build_runtime(config_for(tmp_path),compatibility=False)
    try:
        owner = graph_for(runtime).transcode_service
        assert runtime.transcodes.write_status.__self__ is owner
        runtime.transcodes.write_status('a'*64,{'status':'stopped','extra':'retained'})
        assert runtime.transcodes.read_status('a'*64)['extra'] == 'retained'
    finally:
        runtime.close()


@pytest.mark.parametrize('pattern', ('monitor.write_transcode_status',
    'callback=monitor.write_transcode_status\nuse(callback)',
    "getattr(monitor,'write_transcode_status')", "operator.attrgetter('write_transcode_status')(monitor)"))
def test_gate_rejects_old_status_writer_in_composition(tmp_path,pattern):
    import runpy

    root = Path(__file__).resolve().parents[1]
    checker = runpy.run_path(str(root/'tools/check_legacy_boundaries.py'))
    path = tmp_path/'backend/ab_monitor/integrations/legacy.py'
    path.parent.mkdir(parents=True)
    code = 'def build_runtime():\n'+'\n'.join('    '+line for line in pattern.splitlines())
    assert any('transcode write binding' in row for row in checker['find_violations'](path,tmp_path,code))


def test_gate_requires_fixed_status_write_facade_with_exact_arguments(tmp_path):
    import ast
    import runpy

    root = Path(__file__).resolve().parents[1]
    checker = runpy.run_path(str(root/'tools/check_legacy_boundaries.py'))
    source = (root/'ab_bangumi_monitor.py').read_text()
    assert checker['transcode_write_ownership_violations'](root) == []
    tree = ast.parse(source)
    owner = next(n for n in tree.body if isinstance(n,ast.ClassDef) and n.name=='Monitor')
    owner.body = [n for n in owner.body if not isinstance(n,ast.FunctionDef) or n.name!='write_transcode_status']
    path = tmp_path/'ab_bangumi_monitor.py'
    path.write_text(ast.unparse(tree))
    assert checker['transcode_write_ownership_violations'](tmp_path)
    path.write_text(source.replace('self.transcode_service.write_transcode_status(key, value)',
        'self.transcode_service.write_transcode_status(key, {})'))
    assert checker['transcode_write_ownership_violations'](tmp_path)
    path.write_text(source+'\nwrite_transcode_status=lambda key,value: None\n')
    assert checker['transcode_write_ownership_violations'](tmp_path)

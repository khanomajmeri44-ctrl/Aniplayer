from __future__ import annotations

import json
from pathlib import Path
from types import SimpleNamespace

import pytest
from runtime_test_support import graph_for
from transcode_session_parity_scenarios import covering_observations, playlist_observations

ROOT = Path(__file__).resolve().parents[1]


def test_13_actual_original_playlist_observations(tmp_path):
    from ab_monitor.playback.transcode_store import HlsPlaylistReader

    expected = json.loads((ROOT / "tests/fixtures/transcode_sessions_original.json").read_text())
    expected = [row for row in expected if row["case"].startswith("playlist-")]
    assert len(expected) == 13
    assert playlist_observations(HlsPlaylistReader(), tmp_path) == expected


@pytest.mark.parametrize("outcome", ["value", "error"])
def test_cancellation_after_playlist_read_does_not_return_ready_or_swallow_error(tmp_path, outcome):
    from ab_monitor.jobs.execution import ExecutionCanceled
    from ab_monitor.playback.transcode_store import HlsPlaylistReader

    canceled = False
    def check():
        if canceled:
            raise ExecutionCanceled("controlled interrupted playlist")
    def content(path, root):
        nonlocal canceled
        canceled = True
        if outcome == "error":
            raise OSError("controlled late read failure")
        return "#EXTM3U\n#EXTINF:4.000,\nseg.ts\n"
    reader = HlsPlaylistReader(files=SimpleNamespace(
        is_file=lambda path, root: True, size=lambda path, root: 128, text=content,
    ), execution=SimpleNamespace(checkpoint=check))
    with pytest.raises(ExecutionCanceled):
        reader.read_transcode_playlist_state(tmp_path / "index.m3u8", tmp_path)


def test_9_actual_original_cache_selection_observations(tmp_path):
    from ab_monitor.playback.transcode_store import TranscodeSessionSelector

    original = json.loads((ROOT / "tests/fixtures/transcode_sessions_original.json").read_text())
    expected = [row for row in original if row["case"].startswith("cover-")]
    assert len(expected) == 9
    assert covering_observations(TranscodeSessionSelector(), tmp_path) == expected


@pytest.mark.parametrize("signal", ["cancel", "reclaim"])
@pytest.mark.parametrize("outcome", ["value", "error"])
def test_actual_sqlite_stop_after_blocked_status_read_refuses_selection(tmp_path, signal, outcome):
    import threading
    import time

    from ab_monitor.capabilities.external import external_execution
    from ab_monitor.jobs import BackgroundJobService, JobActor, JobSubmission, SqliteJobStore
    from ab_monitor.jobs.execution import ExecutionCanceled, ExecutionLost
    from ab_monitor.playback.rules import video_cache_key
    from ab_monitor.playback.transcode_store import TranscodeSessionSelector
    from ab_monitor.repositories.state import StateRepository

    repository = StateRepository(tmp_path / "state.db")
    repository.initialize()
    jobs = BackgroundJobService(SqliteJobStore(repository, tmp_path / "jobs.lock"))
    actor = JobActor(user_id="owner")
    identifier = jobs.submit(JobSubmission(job_type="agent_search", title="cache selection", actor=actor)).job["id"]
    claim = jobs.claim(identifier)
    context = jobs.execution_context(identifier, claim.token)
    media = tmp_path / "source.mkv"
    media.write_bytes(b"source preserved")
    cache = tmp_path / "cache"
    key = video_cache_key(media, "h720")
    directory = cache / key
    directory.mkdir(parents=True)
    (directory / "status.json").write_text('{"source":{"start_time":0,"duration":1440}}')
    entered, release = threading.Event(), threading.Event()
    values, errors = [], []
    selector = TranscodeSessionSelector()
    def read_status(current):
        assert current == key
        entered.set()
        assert release.wait(5)
        if outcome == "error":
            raise OSError("controlled late status")
        return {"key": key, "status": "ready", "ready": True, "transcoded_until": 1440}
    def execute():
        try:
            with external_execution(context.checkpoint, context.commit):
                values.append(selector.find_covering_transcode_session(
                    cache, path=media, variant_for=lambda start: "h720", position=10, read_status=read_status))
        except Exception as error:
            errors.append(error)
    worker = threading.Thread(target=execute)
    worker.start()
    try:
        assert entered.wait(3)
        started = time.monotonic()
        for _ in range(100):
            assert jobs.get(identifier)["status"] == "running"
        assert time.monotonic() - started < 5
        if signal == "cancel":
            jobs.job_action({"job_id": identifier, "action": "cancel"}, actor)
        else:
            jobs.recover_after_restart(requeue=True)
            assert jobs.claim(identifier).ok
    finally:
        release.set()
        worker.join(5)
        repository.engine.dispose()
    assert not worker.is_alive() and not values
    assert len(errors) == 1 and isinstance(errors[0], ExecutionCanceled if signal == "cancel" else ExecutionLost)
    assert media.read_bytes() == b"source preserved"


def test_playlist_outside_segment_is_not_ready_and_does_not_touch_foreign_file(tmp_path):
    from ab_monitor.playback.transcode_store import HlsPlaylistReader

    directory = tmp_path / 'session'
    directory.mkdir()
    outside = tmp_path / 'foreign.ts'
    outside.write_bytes(b'foreign file preserved')
    playlist = directory / 'index.m3u8'
    playlist.write_text('#EXTM3U\n#EXTINF:4.000,\n../foreign.ts\n#EXT-X-ENDLIST\n')
    state = HlsPlaylistReader().read_transcode_playlist_state(playlist, directory)
    assert not state['ready'] and not state['finished'] and state['transcoded_seconds'] == 0
    assert outside.read_bytes() == b'foreign file preserved'


def test_18_actual_original_status_and_path_observations(tmp_path):
    from ab_monitor.playback.transcode_store import TranscodeSessionStore
    from transcode_session_parity_scenarios import status_and_path_observations

    original = json.loads((ROOT / 'tests/fixtures/transcode_sessions_original.json').read_text())
    expected = [row for row in original if row['case'].startswith(('status-', 'paths-'))]
    assert len(expected) == 18
    assert status_and_path_observations(TranscodeSessionStore, tmp_path) == expected


def test_actual_runtime_transcode_reads_and_active_keys_use_new_owner(tmp_path):
    from ab_monitor.integrations.legacy import build_runtime
    from ab_monitor.playback.transcode_store import TranscodeSessionStore
    from test_metadata_callers import config_for

    runtime = build_runtime(config_for(tmp_path), compatibility=False)
    try:
        owner = graph_for(runtime).transcode_service
        assert isinstance(owner.sessions, TranscodeSessionStore)
        assert runtime.transcodes.read_status.__self__ is owner
        assert runtime.transcodes.process_running.__self__ is owner
        assert runtime.transcodes.active_keys.__self__ is owner
        assert runtime.transcodes.read_status('a' * 64)['ready'] is False
    finally:
        runtime.close()


TRANSCODE_READ_METHODS = ('transcode_paths', 'transcode_pid_running',
    'collect_active_transcode_keys_locked', 'read_transcode_status',
    'transcode_status_payload', 'transcode_heartbeat_payload')
TRANSCODE_READ_EXPORTS = ('read_transcode_playlist_state', 'find_covering_transcode_session',
    'TRANSCODE_REUSE_CATCHUP_LIMIT_SECONDS', 'TRANSCODE_REUSE_COVER_MARGIN_SECONDS')


@pytest.mark.parametrize('name', TRANSCODE_READ_METHODS + TRANSCODE_READ_EXPORTS)
@pytest.mark.parametrize('pattern', ('monitor.{name}', 'callback = monitor.{name}\nuse(callback)',
    "getattr(monitor, '{name}')", "operator.attrgetter('{name}')(monitor)"))
def test_gate_rejects_old_transcode_read_bindings_in_composition(tmp_path, name, pattern):
    import runpy

    checker = runpy.run_path(str(ROOT / 'tools/check_legacy_boundaries.py'))
    path = tmp_path / 'backend/ab_monitor/integrations/legacy.py'
    path.parent.mkdir(parents=True)
    code = 'def build_runtime():\n' + '\n'.join('    ' + row for row in pattern.format(name=name).splitlines())
    messages = checker['find_violations'](path, tmp_path, code)
    assert any('transcode read binding' in message for message in messages), messages


@pytest.mark.parametrize('name', TRANSCODE_READ_METHODS + TRANSCODE_READ_EXPORTS)
def test_gate_requires_fixed_read_facades_and_rejects_duplicate_owners(tmp_path, name):
    import ast
    import runpy

    checker = runpy.run_path(str(ROOT / 'tools/check_legacy_boundaries.py'))
    source = (ROOT / 'ab_bangumi_monitor.py').read_text()
    assert checker['transcode_store_ownership_violations'](ROOT) == []
    tree = ast.parse(source)
    if name in TRANSCODE_READ_METHODS:
        owner = next(node for node in tree.body if isinstance(node, ast.ClassDef) and node.name == 'Monitor')
        owner.body = [node for node in owner.body if name not in checker['bound_names'](node)]
    else:
        tree.body = [node for node in tree.body if name not in checker['bound_names'](node)]
    (tmp_path / 'ab_bangumi_monitor.py').write_text(ast.unparse(tree))
    assert any(name in message for message in checker['transcode_store_ownership_violations'](tmp_path))
    (tmp_path / 'ab_bangumi_monitor.py').write_text(source + '\n' + name + ' = None\n')
    assert any(name in message for message in checker['transcode_store_ownership_violations'](tmp_path))


def test_independent_child_reads_without_loading_legacy_and_checks_import_source(tmp_path):
    import os
    import subprocess
    import sys

    code = '''import importlib.abc,json,sys
from pathlib import Path
root=Path(sys.argv[1]).resolve();cache=Path(sys.argv[2]);cache.mkdir()
class NoLegacy(importlib.abc.MetaPathFinder):
 def find_spec(self,fullname,path=None,target=None):
  if fullname in {'ab_bangumi_monitor','ab_monitor_legacy_core'}:raise AssertionError(fullname)
sys.meta_path.insert(0,NoLegacy())
from ab_monitor.playback import transcode_store,transcode_files,transcode_processes
for module in (transcode_store,transcode_files,transcode_processes):assert Path(module.__file__).resolve().is_relative_to(root/'backend')
owner=transcode_store.TranscodeSessionStore(directory=lambda:cache)
assert owner.read_transcode_status('a'*64)['status']=='idle'
assert owner.active_keys()==set()
assert not any(n in sys.modules for n in ('ab_bangumi_monitor','ab_monitor_legacy_core'))
print('independent source verified')'''
    env = dict(os.environ, PYTHONPATH=str(ROOT / 'backend'))
    result = subprocess.run([sys.executable, '-c', code, str(ROOT), str(tmp_path / 'cache')],
        env=env, cwd=tmp_path, capture_output=True, text=True, timeout=10)
    assert result.returncode == 0, result.stderr
    assert 'independent source verified' in result.stdout


def test_native_file_reader_rejects_fifo_and_outside_alias_and_closes_owned_fd(tmp_path):
    import os
    import time

    from ab_monitor.playback.transcode_files import GuardedTranscodeCacheFiles

    files = GuardedTranscodeCacheFiles()
    root = tmp_path / 'cache'
    root.mkdir()
    outside = tmp_path / 'outside.json'
    outside.write_bytes(b'foreign preserved')
    alias = root / 'alias.json'
    alias.symlink_to(outside)
    with pytest.raises(OSError, match='不在会话目录内'):
        files.text(alias, root)
    pipe = root / 'pipe'
    os.mkfifo(pipe)
    start = time.monotonic()
    with pytest.raises(OSError, match='不是普通文件'):
        files.text(pipe, root)
    assert time.monotonic() - start < 1
    text = root / 'status.json'
    text.write_bytes(b'{"extra":"kept"}\xff')
    fd_root = Path('/proc/self/fd') if Path('/proc/self/fd').is_dir() else Path('/dev/fd')
    before = len(list(fd_root.iterdir()))
    for _ in range(30):
        assert files.text(text, root) == '{"extra":"kept"}\ufffd'
    assert len(list(fd_root.iterdir())) <= before + 1
    assert outside.read_bytes() == b'foreign preserved'


def test_guarded_file_shared_flight_keeps_waiter_context_when_owner_canceled(tmp_path, monkeypatch):
    import threading
    import time

    from ab_monitor.capabilities.external import external_execution
    from ab_monitor.jobs.execution import ExecutionCanceled
    from ab_monitor.media_storage import MediaStorageGuard
    from ab_monitor.playback.transcode_files import GuardedTranscodeCacheFiles

    root = tmp_path.resolve()
    path = root / 'status.json'
    path.write_text('{}')
    entered, release, cancel, waiter_entered = (threading.Event() for _ in range(4))
    results, errors, calls = [], [], []
    files = GuardedTranscodeCacheFiles(guard=MediaStorageGuard())
    original = files._checked
    def checked(target, base):
        calls.append((target, base))
        entered.set()
        assert release.wait(3)
        return original(target, base)
    monkeypatch.setattr(files, '_checked', checked)
    def checkpoint():
        if cancel.is_set():
            raise ExecutionCanceled('controlled owner cancellation')
    def owner():
        try:
            with external_execution(checkpoint):
                results.append(('owner', files.is_file(path, root)))
        except Exception as error:
            errors.append(error)
    def waiter():
        waiter_entered.set()
        results.append(('waiter', files.is_file(path, root)))
    first, second = threading.Thread(target=owner), threading.Thread(target=waiter)
    first.start()
    try:
        assert entered.wait(2)
        second.start()
        assert waiter_entered.wait(2)
        time.sleep(0.03)
        cancel.set()
        first.join(1)
        assert not first.is_alive()
    finally:
        release.set()
        first.join(3)
        if second.ident is not None:
            second.join(3)
    assert results == [('waiter', True)] and len(calls) == 1
    assert len(errors) == 1 and isinstance(errors[0], ExecutionCanceled)
    assert not second.is_alive() and path.read_text() == '{}'


def test_guarded_file_deadline_cools_root_and_late_success_clears_it(tmp_path, monkeypatch):
    import threading
    import time

    from ab_monitor.media_storage import MediaStorageGuard, MediaStorageHang
    from ab_monitor.playback.transcode_files import GuardedTranscodeCacheFiles

    guard = MediaStorageGuard(root_cooldown=30)
    files = GuardedTranscodeCacheFiles(guard=guard, timeout=0.06)
    root = tmp_path.resolve()
    path = root / 'status.json'
    path.write_text('{}')
    release = threading.Event()
    original = files._checked
    def blocked(target, base):
        assert release.wait(3)
        return original(target, base)
    monkeypatch.setattr(files, '_checked', blocked)
    start = time.monotonic()
    try:
        with pytest.raises(MediaStorageHang):
            files.is_file(path, root)
        assert time.monotonic() - start < 1 and guard.check_blocked(path)
        with pytest.raises(MediaStorageHang):
            files.is_file(path, root)
    finally:
        release.set()
    deadline = time.monotonic() + 2
    while guard.check_blocked(path) and time.monotonic() < deadline:
        time.sleep(0.01)
    assert not guard.check_blocked(path) and files.is_file(path, root)


@pytest.mark.parametrize('stage', ('status', 'active', 'pid', 'playlist', 'log'))
@pytest.mark.parametrize('signal', ('cancel', 'reclaim'))
@pytest.mark.parametrize('outcome', ('value', 'error'))
def test_actual_sqlite_status_read_refuses_late_ports_at_every_read_stage(tmp_path, stage, signal, outcome):
    import threading
    import time

    from ab_monitor.capabilities.external import external_execution
    from ab_monitor.jobs import BackgroundJobService, JobActor, JobSubmission, SqliteJobStore
    from ab_monitor.jobs.execution import ExecutionCanceled, ExecutionLost
    from ab_monitor.playback.transcode_store import TranscodeSessionStore
    from ab_monitor.repositories.state import StateRepository

    repository = StateRepository(tmp_path / 'state.db')
    repository.initialize()
    jobs = BackgroundJobService(SqliteJobStore(repository, tmp_path / 'jobs.lock'))
    actor = JobActor(user_id='owner')
    identifier = jobs.submit(JobSubmission(job_type='agent_search', title='transcode read', actor=actor)).job['id']
    claim = jobs.claim(identifier)
    context = jobs.execution_context(identifier, claim.token)
    root = tmp_path / 'cache'
    directory = root / ('a' * 64)
    directory.mkdir(parents=True)
    (directory / 'status.json').write_text('{"status":"failed","error":"test"}')
    source = tmp_path / 'source.mkv'
    source.write_bytes(b'source preserved')
    entered, release = threading.Event(), threading.Event()
    values, errors = [], []
    def block(value):
        entered.set()
        assert release.wait(5)
        if outcome == 'error':
            raise OSError('controlled late ' + stage)
        return value
    class Files:
        def resolve(self, path):
            return path.resolve()
        def is_file(self, path, base):
            return path.name in ('status.json', 'index.m3u8', 'ffmpeg.log', 'seg.ts')
        def size(self, path, base):
            return 120
        def text(self, path, base):
            content = ('{"status":"failed","error":"test","extra":"keep"}' if path.name == 'status.json'
                else '#EXTM3U\n#EXTINF:4.0,\nseg.ts\n' if path.name == 'index.m3u8' else 'controlled log')
            target = {'status':'status.json', 'playlist':'index.m3u8', 'log':'ffmpeg.log'}.get(stage)
            return block(content) if path.name == target else content
        def status_files(self, base, limit):
            return block(()) if stage == 'active' else ()
    class Processes:
        def is_running(self, key, status):
            return block(False) if stage == 'pid' else False
    owner = TranscodeSessionStore(directory=lambda: root, files=Files(), processes=Processes())
    def execute():
        try:
            with external_execution(context.checkpoint, context.commit):
                values.append(owner.read_transcode_status('a' * 64))
        except Exception as error:
            errors.append(error)
    worker = threading.Thread(target=execute)
    worker.start()
    try:
        assert entered.wait(3)
        started = time.monotonic()
        for _ in range(100):
            assert jobs.get(identifier)['status'] == 'running'
        assert time.monotonic() - started < 5
        if signal == 'cancel':
            jobs.job_action({'job_id':identifier, 'action':'cancel'}, actor)
        else:
            jobs.recover_after_restart(requeue=True)
            assert jobs.claim(identifier).ok
    finally:
        release.set()
        worker.join(5)
        repository.engine.dispose()
    assert not worker.is_alive() and not values
    assert len(errors) == 1 and isinstance(errors[0], ExecutionCanceled if signal == 'cancel' else ExecutionLost)
    assert source.read_bytes() == b'source preserved'
    assert (directory / 'status.json').read_text() == '{"status":"failed","error":"test"}'


def test_actual_runtime_directory_changes_follow_new_read_owner(tmp_path):
    from ab_monitor.integrations.legacy import build_runtime
    from test_metadata_callers import config_for

    runtime = build_runtime(config_for(tmp_path), compatibility=False)
    try:
        owner = graph_for(runtime).transcode_service
        key = 'a' * 64
        first = runtime.transcodes.read_status(key)
        updated = tmp_path / 'updated-cache'
        directory = updated / key
        directory.mkdir(parents=True)
        (directory / 'status.json').write_text('{"status":"stopped","extra":"updated"}')
        graph_for(runtime).settings.transcode_dir = updated
        second = runtime.transcodes.read_status(key)
        assert runtime.transcodes.read_status.__self__ is owner
        assert first['status'] == 'idle' and second['status'] == 'stopped' and second['extra'] == 'updated'
    finally:
        runtime.close()


def test_active_registry_prunes_completed_local_process_and_checks_valid_cached_keys(tmp_path):
    from ab_monitor.playback.transcode_store import TranscodeSessionStore

    class Process:
        def __init__(self, done):
            self.done = done
        def poll(self):
            return 0 if self.done else None
    records = {'a' * 64: Process(False), 'b' * 64: Process(True)}
    calls = []
    class Checks:
        def is_running(self, key, status):
            calls.append(key)
            return key == 'c' * 64
    for key, state in [('c' * 64, 'running'), ('d' * 64, 'ready'), ('invalid', 'running')]:
        directory = tmp_path / key
        directory.mkdir()
        (directory / 'status.json').write_text(json.dumps({'status':state}))
    owner = TranscodeSessionStore(directory=lambda: tmp_path, processes=Checks(), records=records)
    assert owner.active_keys() == {'a' * 64, 'c' * 64}
    assert set(records) == {'a' * 64} and calls == ['c' * 64]


def test_read_transcode_status_preserves_stopping_while_process_exiting(tmp_path):
    from ab_monitor.playback.transcode_store import TranscodeSessionStore

    key = 'e' * 64
    directory = tmp_path / key
    directory.mkdir()
    (directory / 'seg_000.ts').write_bytes(b'ts')
    (directory / 'index.m3u8').write_text('#EXTM3U\n#EXTINF:6.0,\nseg_000.ts\n', encoding='utf-8')
    (directory / 'status.json').write_text(
        json.dumps({'status': 'stopping', 'ready': False, 'stop_requested_at': '2026-12-09T00:00:00Z'}),
        encoding='utf-8',
    )

    class StoppingProcess:
        def poll(self):
            return None

    owner = TranscodeSessionStore(directory=lambda: tmp_path, records={key: StoppingProcess()})
    status = owner.read_transcode_status(key)
    assert status['status'] == 'stopping'
    assert status['ready'] is False


def test_playlist_reader_batches_segment_checks_with_list_regular_files(tmp_path):
    from ab_monitor.playback.transcode_store import HlsPlaylistReader

    playlist = tmp_path / 'index.m3u8'
    segments = [f'seg_{i:03d}.ts' for i in range(40)]
    for name in segments:
        (tmp_path / name).write_bytes(b'x')
    playlist.write_text('#EXTM3U\n' + ''.join(f'#EXTINF:6.0,\n{name}\n' for name in segments), encoding='utf-8')

    calls = {'is_file': 0, 'list_regular_files': 0}

    class CountingFiles:
        def is_file(self, path, root):
            calls['is_file'] += 1
            return path.is_file()

        def size(self, path, root):
            return path.stat().st_size

        def text(self, path, root):
            return path.read_text(encoding='utf-8')

        def list_regular_files(self, directory, root):
            calls['list_regular_files'] += 1
            return frozenset(p.name for p in directory.iterdir() if p.is_file())

    state = HlsPlaylistReader(files=CountingFiles()).read_transcode_playlist_state(playlist, tmp_path)
    assert state['ready'] is True
    assert state['transcoded_seconds'] == 240.0
    assert calls['list_regular_files'] == 1
    assert calls['is_file'] == 1  # playlist existence check only, not 40 per-segment checks

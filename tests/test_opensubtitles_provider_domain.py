import importlib
import io
from types import SimpleNamespace

import pytest
from runtime_test_support import graph_for, jobs_for


def test_independent_provider_preserves_request_headers_body_and_timeout():
    module = importlib.import_module('ab_monitor.playback.subtitle_providers')
    credentials = module.OpenSubtitlesConfiguration('controlled-key', 'https://controlled.invalid/api/v1', 3)
    requests = []
    def opened(request, timeout):
        requests.append((request, timeout))
        return io.BytesIO(b'{"data":[]}')
    provider = module.OpenSubtitlesProvider(transport=lambda: SimpleNamespace(open=opened))
    assert provider.api_request(credentials, '/download', data={'file_id': 23}) == {'data': []}
    request, timeout = requests[0]
    assert request.get_method() == 'POST' and request.full_url.endswith('/api/v1/download')
    assert request.data == b'{"file_id": 23}' and timeout == 8
    assert request.get_header('Api-key') == 'controlled-key'
    assert request.get_header('Content-type') == 'application/json'


@pytest.mark.parametrize('outcome', ['data', 'error'])
def test_provider_cancellation_after_read_refuses_late_data_or_error(outcome):
    from ab_monitor.capabilities.external import external_execution
    from ab_monitor.jobs.execution import ExecutionCanceled
    module = importlib.import_module('ab_monitor.playback.subtitle_providers')
    canceled = False
    class Response:
        def read(self, amount=None):
            nonlocal canceled
            canceled = True
            if outcome == 'error':
                raise OSError('controlled late read error')
            return b'{"data":[]}'
    def checkpoint():
        if canceled:
            raise ExecutionCanceled('controlled read cancellation')
    provider = module.OpenSubtitlesProvider(transport=lambda: SimpleNamespace(open=lambda *a, **k: Response()))
    credentials = module.OpenSubtitlesConfiguration('controlled-key', 'https://controlled.invalid/api/v1', 3)
    with external_execution(checkpoint):
        with pytest.raises(ExecutionCanceled):
            provider.api_request(credentials, '/subtitles', query={'query': 'controlled'})
        canceled = False


def test_new_service_owns_search_and_probe_rules():
    module = importlib.import_module('ab_monitor.playback.opensubtitles')
    rows = [
        {'attributes': {'files': [{'file_id': 1, 'file_name': 'en.srt'}], 'language': 'en', 'download_count': 9}},
        {'attributes': {'files': [{'file_id': 2, 'file_name': 'zh.srt'}], 'language': 'chi', 'download_count': 2}},
    ]
    provider = SimpleNamespace(api_request=lambda *a, **k: {'data': rows, 'total': 2})
    service = module.OpenSubtitlesService(configuration=lambda: {
        'opensubtitles_enabled': True, 'opensubtitles_api_key': 'controlled-key',
        'opensubtitles_base_url': 'https://controlled.invalid/api/v1'}, timeout=lambda: 3,
        validate_base_url=lambda value: value, provider=provider,
        video=lambda *a: {'item': {'title': 'Demo [group] (TV)'}, 'file': {'name': 'Demo S01E01.mkv'}},
        save_subtitle=lambda *a: {}, clock=iter([10000, 10000.025]).__next__)
    result = service.search_opensubtitles_payload(8, 1, 0)
    assert [row['file_id'] for row in result['results']] == [2, 1]
    assert result['query'] == 'Demo Demo S01E01.mkv'
    result = service.test_opensubtitles_settings_payload({})
    assert result['ok'] and result['test_query_results'] == 2 and 'controlled-key' not in repr(result)


def test_actual_runtime_exposes_new_subtitle_provider_and_fixed_save_owner(tmp_path):
    from ab_monitor.integrations.legacy import build_runtime
    from ab_monitor.playback.opensubtitles import OpenSubtitlesService
    from test_metadata_callers import config_for
    runtime = build_runtime(config_for(tmp_path), compatibility=False)
    try:
        assert isinstance(runtime.opensubtitles, OpenSubtitlesService)
        assert runtime.opensubtitles is graph_for(runtime).opensubtitles_service
        assert runtime.opensubtitles.video.__self__ is runtime.playback_sources
        assert runtime.opensubtitles.save_subtitle.__self__ is runtime.subtitles
    finally:
        runtime.close()


def test_actual_original_32_observations_with_new_provider_service_and_store(tmp_path):
    import hashlib
    import json
    from pathlib import Path

    from opensubtitles_parity_scenarios import observations
    fixture = Path(__file__).parent / 'fixtures/opensubtitles_original.json'
    assert hashlib.sha256(fixture.read_bytes()).hexdigest() == '6332c3c01030c34a5d3526da4a10e4e95ce1d434d261a57bda524a4e406f4022'
    expected, actual = json.loads(fixture.read_text()), observations(tmp_path)
    assert len(expected) == len(actual) == 32
    for left, right in zip(actual, expected, strict=True):
        assert left == right, {key: (left.get(key), right.get(key)) for key in left.keys() | right.keys() if left.get(key) != right.get(key)}


@pytest.mark.parametrize('name', ['test_opensubtitles_settings_payload', 'opensubtitles_settings',
    'curl_request_bytes', 'opensubtitles_request', 'opensubtitles_download_bytes',
    'search_opensubtitles_payload', 'download_opensubtitles_payload'])
def test_gate_blocks_old_provider_operations_even_in_composition(tmp_path, name):
    import runpy
    from pathlib import Path
    checker = runpy.run_path(str(Path(__file__).resolve().parents[1] / 'tools/check_legacy_boundaries.py'))
    target = tmp_path / 'backend/ab_monitor/integrations/legacy.py'
    target.parent.mkdir(parents=True)
    for expression in [f'monitor.{name}()', f'callback = monitor.{name}',
        f"getattr(monitor, '{name}')()", f"from operator import attrgetter\nattrgetter('{name}')(monitor)"]:
        target.write_text(expression)
        assert checker['main'](['--root', str(tmp_path)]) == 1, expression


@pytest.mark.parametrize('name', ['test_opensubtitles_settings_payload', 'opensubtitles_settings',
    'curl_request_bytes', 'opensubtitles_request', 'opensubtitles_download_bytes',
    'search_opensubtitles_payload', 'download_opensubtitles_payload'])
def test_gate_requires_each_provider_facade_when_new_service_imported(tmp_path, name):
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
    assert any('missing opensubtitles service facade ' + name in value
        for value in checker['embedded_ownership_violations'](tmp_path))


@pytest.mark.parametrize('interruption', ['cancel', 'reclaim'])
@pytest.mark.parametrize('outcome', ['data', 'error'])
@pytest.mark.parametrize('blocked_stage', ['network', 'archive'])
def test_actual_sqlite_download_late_network_or_archive_cannot_publish(tmp_path, monkeypatch, interruption, outcome, blocked_stage):
    import json
    import threading
    import time

    from ab_monitor.capabilities.external import external_execution
    from ab_monitor.integrations.legacy import build_runtime
    from ab_monitor.jobs import JobActor, JobSubmission
    from ab_monitor.jobs.execution import ExecutionCanceled, ExecutionLost
    from ab_monitor.playback import opensubtitles as domain
    from ab_monitor.playback.subtitle_mutations import subtitle_write_authorization
    from test_metadata_callers import config_for
    runtime = build_runtime(config_for(tmp_path), compatibility=False)
    root = tmp_path / 'media'
    root.mkdir()
    video = root / 'video.mkv'
    video.write_bytes(b'preserve-media')
    owner = runtime.opensubtitles
    owner.configuration = lambda: {'opensubtitles_enabled': True, 'opensubtitles_api_key': 'controlled-key',
        'opensubtitles_base_url': 'https://controlled.invalid/api/v1'}
    owner.video = lambda *a: {'episode': 1, 'file': {'path': video, 'name': video.name}, 'item': {'title': 'Demo'}}
    runtime.subtitles.video = owner.video
    runtime.subtitles.ensure_media_file_path = lambda path: path
    runtime.subtitles.embedded_streams = lambda path: []
    jobs, actor = jobs_for(runtime), JobActor(user_id='owner')
    identifier = jobs.submit(JobSubmission(job_type='agent_search', title='subtitle', actor=actor)).job['id']
    claim = jobs.claim(identifier)
    context = jobs.execution_context(identifier, claim.token)
    entered, release = threading.Event(), threading.Event()
    errors, values, phases, requests = [], [], [], []
    data = b'1\n00:00:01,000 --> 00:00:02,000\ncontrolled\n'
    def blocked():
        entered.set()
        assert release.wait(5)
        if outcome == 'error':
            raise OSError('controlled late download failure')
        return data
    class Response:
        def __init__(self) -> None:
            self.served = False
        def read(self, amount=None):
            # 分块读取语义: 首读触发阻塞点, 后续 EOF(与真实传输一致)。
            if self.served:
                return b''
            self.served = True
            return blocked() if blocked_stage == 'network' else data
    def opening(request, timeout):
        requests.append(request.full_url)
        if '/subtitles?' in request.full_url:
            return io.BytesIO(json.dumps({'data': [{'attributes': {'files': [{'file_id': 23, 'file_name': 'remote.srt'}]}}]}).encode())
        if request.full_url.endswith('/download'):
            return io.BytesIO(b'{"link":"https://controlled.invalid/file","file_name":"remote.srt"}')
        assert request.full_url == 'https://controlled.invalid/file'
        return Response()
    owner.provider.target_gate = lambda _host: False  # 假域名回放, 真门语义由 test_security_review_20261105 覆盖
    owner.provider.transport = lambda: SimpleNamespace(open=opening)
    if blocked_stage == 'archive':
        original = domain.extract_subtitle_archive
        def archive(content, name):
            blocked()
            return original(content, name)
        monkeypatch.setattr(domain, 'extract_subtitle_archive', archive)
    def authorize():
        assert jobs.enter_uncancelable_phase(identifier, token=claim.token, reason='subtitle publication')
        phases.append(identifier)
    def execute():
        try:
            with external_execution(context.checkpoint, context.commit), subtitle_write_authorization(authorize):
                values.append(owner.download_opensubtitles_payload(8, 1, 0))
        except Exception as error:
            errors.append(error)
    worker = threading.Thread(target=execute)
    worker.start()
    try:
        assert entered.wait(2)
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
        assert not worker.is_alive() and not values and not phases and len(requests) == 3
        assert len(errors) == 1 and isinstance(errors[0], ExecutionCanceled if interruption == 'cancel' else ExecutionLost)
        assert not list(root.glob('*.srt')) and not list(root.glob('*.stage'))
        assert video.read_bytes() == b'preserve-media'
    finally:
        runtime.close()


def test_external_empty_subtitle_keeps_actual_original_download_semantics(tmp_path):
    import threading

    from ab_monitor.playback.subtitles import SubtitleService
    source = tmp_path / 'video.mkv'
    source.write_bytes(b'preserve-media')
    owner = SubtitleService(configuration=lambda: SimpleNamespace(ffmpeg_path='unused'), cache=None,
        ensure_media_file_path=lambda path: path, extraction_lock=lambda key: threading.Lock(), timestamp=lambda: '',
        video=lambda *a: {'episode': 1, 'file': {'path': source, 'name': source.name}}, embedded_streams=lambda path: [])
    value = owner.store_external_subtitle(8, 1, 0, 'OpenSubtitles.remote.srt', b'', 'opensubtitles')
    assert value['ok'] and value['subtitle']['size'] == 0 and value['subtitle']['source'] == 'opensubtitles'
    assert (tmp_path / value['subtitle']['name']).read_bytes() == b''
    assert source.read_bytes() == b'preserve-media'


@pytest.mark.parametrize('change', ['none', 'selection', 'same-path'])
def test_opensubtitles_uses_the_original_special_and_video_version(tmp_path, change):
    import threading

    from ab_monitor.playback.opensubtitles import OpenSubtitlesService
    from ab_monitor.playback.subtitles import SubtitleService

    root = tmp_path.resolve()
    tv, special, alternate = (root / name for name in ('TV E01.mkv', 'Special SP01.mkv', 'Alternate SP01.mkv'))
    for path in (tv, special, alternate):
        path.write_bytes(b'fixture video')
    selected = special

    def video(_series, episode, _index, kind):
        path = selected if kind == 'sp' else tv
        return {'episode': episode, 'item': {'title': 'Demo'}, 'file': {'path': path, 'name': path.name}}

    def download(_configuration, _url):
        nonlocal selected
        if change == 'selection':
            selected = alternate
        if change == 'same-path':
            alternate.replace(special)
        return b'1\n00:00:01,000 --> 00:00:02,000\nspecial subtitle\n'

    subtitles = SubtitleService(configuration=lambda: SimpleNamespace(ffmpeg_path='unused'), cache=None,
        ensure_media_file_path=lambda path: path, extraction_lock=lambda key: threading.Lock(), timestamp=lambda: '',
        video=video)
    provider = SimpleNamespace(
        api_request=lambda _config, path, **_: (
            {'data': [{'attributes': {'files': [{'file_id': 23, 'file_name': 'remote.srt'}]}}]}
            if path == '/subtitles' else {'link': 'https://controlled.invalid/file'}),
        download_bytes=download,
    )
    owner = OpenSubtitlesService(configuration=lambda: {'opensubtitles_enabled': True, 'opensubtitles_api_key': 'test'},
        timeout=lambda: 3, validate_base_url=lambda url: url, provider=provider,
        video=video, save_subtitle=subtitles.store_external_subtitle)

    if change == 'none':
        result = owner.download_opensubtitles_payload(8, 1, 0, 'sp')
        assert result['subtitle']['name'].startswith(special.stem + '.')
        assert list(root.glob('*.srt')) == [root / result['subtitle']['name']]
    else:
        with pytest.raises(ValueError, match='片源已变化'):
            owner.download_opensubtitles_payload(8, 1, 0, 'sp')
        assert not list(root.glob('*.srt'))
        assert not list(root.glob('*.stage'))


def test_authenticated_opensubtitles_special_route_saves_to_special(tmp_path):
    from ab_monitor.main import create_app
    from fastapi.testclient import TestClient
    from test_metadata_callers import config_for

    media = tmp_path / 'media'
    media.mkdir()
    paths = {'tv': media / 'Regular E01.mkv', 'sp': media / 'Special SP01.mkv'}
    for path in paths.values():
        path.write_bytes(b'fixture media')

    def video(_series, episode, _index, kind):
        path = paths[kind]
        return {'episode': episode, 'item': {'title': 'Demo'}, 'file': {'path': path, 'name': path.name}}

    with TestClient(create_app(config_for(tmp_path))) as client:
        route = '/api/subtitles/opensubtitles'
        body = {'bangumi_id': 8, 'episode': 1, 'file': 0, 'episode_kind': 'sp'}
        assert client.post(route, json=body).status_code == 401
        assert client.post('/api/auth/setup', json={'username': 'owner', 'password': 'controlled-password'}).status_code == 200
        graph = graph_for(client.app.state.runtime)
        owner = graph.opensubtitles_service
        owner.configuration = lambda: {'opensubtitles_enabled': True, 'opensubtitles_api_key': 'fixture'}
        owner.video = video
        graph.subtitles.video = video
        graph.subtitles.ensure_media_file_path = lambda path: path
        graph.subtitles.embedded_streams = lambda _path: []
        owner.provider.api_request = lambda _config, path, **_: (
            {'data': [{'attributes': {'files': [{'file_id': 23, 'file_name': 'remote.srt'}]}}]}
            if path == '/subtitles' else {'link': 'https://controlled.invalid/file'})
        data = b'1\n00:00:01,000 --> 00:00:02,000\nspecial route\n'
        owner.provider.download_bytes = lambda _config, _url: data
        result = client.post(route, json=body)
        assert result.status_code == 200, result.text
        path = media / result.json()['subtitle']['name']
        assert path.name.startswith(paths['sp'].stem + '.')
        assert path.read_bytes() == data
        assert list(media.glob('*.srt')) == [path]


def test_external_subtitle_larger_than_declared_stage_limit_cannot_publish(tmp_path):
    import threading

    from ab_monitor.playback.subtitles import SubtitleService
    source = tmp_path / 'video.mkv'
    source.write_bytes(b'preserve-media')
    owner = SubtitleService(configuration=lambda: SimpleNamespace(ffmpeg_path='unused'), cache=None,
        ensure_media_file_path=lambda path: path, extraction_lock=lambda key: threading.Lock(), timestamp=lambda: '',
        video=lambda *a: {'episode': 1, 'file': {'path': source, 'name': source.name}}, embedded_streams=lambda path: [])
    with pytest.raises(ValueError, match='subtitle file is too large'):
        owner.store_external_subtitle(8, 1, 0, 'remote.srt', b' ' * (20 * 1024 * 1024 + 1), 'opensubtitles')
    assert not list(tmp_path.glob('*.srt')) and not list(tmp_path.glob('*.stage'))
    assert source.read_bytes() == b'preserve-media'


def test_actual_same_name_downloads_keep_both_subtitles(tmp_path, monkeypatch):
    import threading

    from ab_monitor.integrations.legacy import build_runtime
    from test_metadata_callers import config_for
    runtime = build_runtime(config_for(tmp_path), compatibility=False)
    root = tmp_path / 'media'
    root.mkdir()
    video = root / 'video.mkv'
    video.write_bytes(b'preserve-media')
    owner = runtime.opensubtitles
    owner.configuration = lambda: {'opensubtitles_enabled': True, 'opensubtitles_api_key': 'controlled-key'}
    owner.video = lambda *a: {'episode': 1, 'file': {'path': video, 'name': video.name}, 'item': {'title': 'Demo'}}
    runtime.subtitles.video = owner.video
    runtime.subtitles.ensure_media_file_path = lambda path: path
    runtime.subtitles.embedded_streams = lambda path: []
    owner.provider.api_request = lambda _cfg, path, **kwargs: (
        {'data': [{'attributes': {'files': [{'file_id': 23, 'file_name': 'remote.srt'}]}}]} if path == '/subtitles'
        else {'link': 'https://controlled.invalid/file', 'file_name': 'remote.srt'})
    owner.provider.download_bytes = lambda _cfg, _url: (
        '1\n00:00:01,000 --> 00:00:02,000\n' + threading.current_thread().name + '\n').encode()
    barrier, stages, mutex = threading.Barrier(2), set(), threading.Lock()
    original = runtime.subtitles.writes.publish_new
    def publish(stage, target, **kwargs):
        with mutex:
            first = stage.path not in stages
            stages.add(stage.path)
        if first:
            barrier.wait(5)
        return original(stage, target, **kwargs)
    monkeypatch.setattr(runtime.subtitles.writes, 'publish_new', publish)
    values, errors = [], []
    def download():
        try:
            values.append(owner.download_opensubtitles_payload(8, 1, 0))
        except Exception as error:
            errors.append(error)
    workers = [threading.Thread(target=download, name=name) for name in ['first-download', 'second-download']]
    try:
        for worker in workers:
            worker.start()
        for worker in workers:
            worker.join(8)
        assert not any(worker.is_alive() for worker in workers) and not errors, errors
        assert len(values) == 2 and len({value['subtitle']['id'] for value in values}) == 2
        assert all(value['subtitle']['source'] == 'opensubtitles' for value in values)
        assert {p.read_text().splitlines()[-1] for p in root.glob('*.srt')} == {'first-download', 'second-download'}
        assert not list(root.glob('*.stage')) and video.read_bytes() == b'preserve-media'
    finally:
        barrier.abort()
        for worker in workers:
            worker.join(5)
        runtime.close()


def test_shared_actual_provider_keeps_two_sqlite_execution_and_configuration_scopes_separate(tmp_path):
    import json
    import threading
    from contextvars import ContextVar

    from ab_monitor.capabilities.external import external_execution
    from ab_monitor.integrations.legacy import build_runtime
    from ab_monitor.jobs import JobActor, JobSubmission
    from ab_monitor.jobs.execution import ExecutionCanceled
    from ab_monitor.playback.subtitle_mutations import subtitle_write_authorization
    from test_metadata_callers import config_for
    runtime = build_runtime(config_for(tmp_path), compatibility=False)
    root = tmp_path / 'media'
    root.mkdir()
    video = root / 'video.mkv'
    video.write_bytes(b'preserve-media')
    owner = runtime.opensubtitles
    scope = ContextVar('controlled-subtitle-scope', default='unbound')
    owner.configuration = lambda: {'opensubtitles_enabled': True, 'opensubtitles_api_key': scope.get(),
        'opensubtitles_base_url': 'https://controlled.invalid/api/v1'}
    owner.video = lambda *a: {'episode': 1, 'file': {'path': video, 'name': video.name}, 'item': {'title': 'Demo'}}
    runtime.subtitles.video = owner.video
    runtime.subtitles.ensure_media_file_path = lambda path: path
    runtime.subtitles.embedded_streams = lambda path: []
    jobs, actor = jobs_for(runtime), JobActor(user_id='owner')
    identifiers, claims, contexts = {}, {}, {}
    for name in ['first', 'second']:
        identifiers[name] = jobs.submit(JobSubmission(job_type='agent_search', title=name, actor=actor)).job['id']
        claims[name] = jobs.claim(identifiers[name])
        contexts[name] = jobs.execution_context(identifiers[name], claims[name].token)
    barrier, canceled = threading.Barrier(2), threading.Event()
    requests, phases, values, errors = [], [], {}, {}
    class Response:
        def __init__(self, name):
            self.name = name
            self.served = False
        def read(self, amount=None):
            # 分块读取语义: 首读触发取消点, 后续 EOF。
            if self.served:
                return b''
            self.served = True
            if barrier.wait(5) == 0:
                jobs.job_action({'job_id': identifiers['first'], 'action': 'cancel'}, actor)
                canceled.set()
            assert canceled.wait(5)
            return ('1\n00:00:01,000 --> 00:00:02,000\n' + self.name + '\n').encode()
    def opening(request, timeout):
        name = scope.get()
        requests.append((name, request.full_url, request.get_header('Api-key')))
        if '/subtitles?' in request.full_url:
            return io.BytesIO(json.dumps({'data': [{'attributes': {'files': [{'file_id': 23, 'file_name': 'remote.srt'}]}}]}).encode())
        if request.full_url.endswith('/download'):
            return io.BytesIO(b'{"link":"https://controlled.invalid/file","file_name":"remote.srt"}')
        return Response(name)
    owner.provider.target_gate = lambda _host: False  # 假域名回放, 真门语义由 test_security_review_20261105 覆盖
    owner.provider.transport = lambda: SimpleNamespace(open=opening)
    def execute(name):
        binding = scope.set(name)
        context = contexts[name]
        def authorize():
            assert jobs.enter_uncancelable_phase(identifiers[name], token=claims[name].token, reason=name)
            phases.append(name)
        try:
            with external_execution(context.checkpoint, context.commit), subtitle_write_authorization(authorize):
                values[name] = owner.download_opensubtitles_payload(8, 1, 0)
        except Exception as error:
            errors[name] = error
        finally:
            scope.reset(binding)
    workers = [threading.Thread(target=execute, args=(name,)) for name in ['first', 'second']]
    try:
        for worker in workers:
            worker.start()
        for worker in workers:
            worker.join(8)
        assert not any(worker.is_alive() for worker in workers)
        assert isinstance(errors.get('first'), ExecutionCanceled) and 'second' not in errors
        assert list(values) == ['second'] and phases == ['second']
        assert len(requests) == 6 and all(key == (None if url.endswith('/file') else name) for name, url, key in requests)
        subtitles = list(root.glob('*.srt'))
        assert len(subtitles) == 1 and subtitles[0].read_text().splitlines()[-1] == 'second'
        assert not list(root.glob('*.stage')) and video.read_bytes() == b'preserve-media'
    finally:
        barrier.abort()
        for worker in workers:
            worker.join(5)
        runtime.close()


def test_independent_child_actual_provider_download_and_publication_never_imports_old_core(tmp_path):
    import os
    import subprocess
    import sys
    from pathlib import Path
    backend = Path(__file__).resolve().parents[1] / 'backend'
    script = '''
import sys,threading,io,json,importlib.abc
from pathlib import Path
from types import SimpleNamespace
class NoLegacy(importlib.abc.MetaPathFinder):
 def find_spec(self,fullname,path=None,target=None):
  if 'ab_bangumi_monitor' in fullname or 'ab_monitor_legacy_core' in fullname:
   raise AssertionError('new subtitle provider attempted old-core import')
sys.meta_path.insert(0,NoLegacy())
from ab_monitor.playback.opensubtitles import OpenSubtitlesService
from ab_monitor.playback.subtitle_providers import OpenSubtitlesProvider
from ab_monitor.playback.subtitles import SubtitleService
root=Path(sys.argv[1]);video=root/'video.mkv';video.write_bytes(b'preserve-media')
def video_payload(*a):return {'episode':1,'file':{'path':video,'name':video.name},'item':{'title':'Demo'}}
subtitles=SubtitleService(configuration=lambda:SimpleNamespace(ffmpeg_path='unused'),cache=None,
 ensure_media_file_path=lambda p:p,extraction_lock=lambda key:threading.Lock(),timestamp=lambda:'',
 video=video_payload,embedded_streams=lambda p:[])
def opening(request,timeout):
 if '/subtitles?' in request.full_url:
  return io.BytesIO(b'{"data":[{"attributes":{"files":[{"file_id":23,"file_name":"remote.srt"}]}}]}')
 if request.full_url.endswith('/download'):
  return io.BytesIO(b'{"link":"https://controlled.invalid/file","file_name":"remote.srt"}')
 assert request.full_url=='https://controlled.invalid/file'
 return io.BytesIO(b'1\\n00:00:01,000 --> 00:00:02,000\\ncontrolled-independent\\n')
owner=OpenSubtitlesService(configuration=lambda:{'opensubtitles_enabled':True,'opensubtitles_api_key':'controlled-key','opensubtitles_base_url':'https://controlled.invalid/api/v1'},
 timeout=lambda:3,validate_base_url=lambda v:v,provider=OpenSubtitlesProvider(transport=lambda:SimpleNamespace(open=opening),target_gate=lambda _host:False),
 video=video_payload,save_subtitle=subtitles.store_external_subtitle)
result=owner.download_opensubtitles_payload(8,1,0)
assert result['ok'] and result['selected']['file_id']==23 and result['subtitle']['source']=='opensubtitles'
assert 'controlled-independent' in (root/result['subtitle']['name']).read_text()
assert video.read_bytes()==b'preserve-media' and not list(root.glob('*.stage'))
assert not any('ab_bangumi_monitor' in name or 'ab_monitor_legacy_core' in name for name in sys.modules)
for name in ['ab_monitor.playback.opensubtitles','ab_monitor.playback.subtitle_providers','ab_monitor.playback.subtitles']:
 assert Path(sys.modules[name].__file__).resolve().is_relative_to(Path(sys.argv[2]))
'''
    result = subprocess.run([sys.executable, '-c', script, str(tmp_path), str(backend)],
        env={**os.environ, 'PYTHONPATH': str(backend)}, capture_output=True, text=True, timeout=20)
    assert result.returncode == 0, result.stderr


def test_actual_runtime_settings_probe_and_client_rebuild_follow_current_private_configuration(tmp_path, monkeypatch):
    from ab_monitor.integrations.legacy import build_runtime
    from test_metadata_callers import config_for
    runtime = build_runtime(config_for(tmp_path), compatibility=False)
    monitor, owner = graph_for(runtime), runtime.opensubtitles
    calls = []
    from ab_monitor.runtime import assembly
    original = assembly.build_purpose_opener
    def opener(settings, purpose):
        if purpose != 'opensubtitles':
            return original(settings, purpose)
        def opened(request, timeout):
            calls.append((request.full_url, request.get_header('Api-key'), timeout))
            return io.BytesIO(b'{"data":[],"total":3}')
        return SimpleNamespace(open=opened)
    monkeypatch.setattr(assembly, 'build_purpose_opener', opener)
    try:
        monitor.app_settings.update_from_payload({'subtitles': {'opensubtitles_enabled': True,
            'opensubtitles_api_key': 'controlled-first'}})
        before = monitor.app_settings.private_payload()
        result = owner.test_opensubtitles_settings_payload({})
        assert result['ok'] and result['test_query_results'] == 3
        assert monitor.app_settings.private_payload() == before
        assert calls[-1][1] == 'controlled-first' and calls[-1][0].endswith('/subtitles?query=test')
        monitor.app_settings.update_from_payload({'subtitles': {'opensubtitles_api_key': 'controlled-second'}})
        runtime.refresh_clients()
        monitor.settings.bgm_timeout_seconds = 19
        assert runtime.opensubtitles is owner and monitor.opensubtitles_service is owner
        owner.video = lambda *a: {'item': {'title': 'Demo'}, 'file': {'name': 'Demo S01E01.mkv'}}
        assert owner.search_opensubtitles_payload(8, 1, 0)['results'] == []
        assert calls[-1][1:] == ('controlled-second', 19)
        before = monitor.app_settings.private_payload()
        result = owner.test_opensubtitles_settings_payload({'subtitles': {'opensubtitles_api_key': 'controlled-preview'}})
        assert result['ok'] and calls[-1][1:] == ('controlled-preview', 19)
        assert 'controlled-preview' not in repr(result) and monitor.app_settings.private_payload() == before
        assert len(calls) == 3
    finally:
        runtime.close()

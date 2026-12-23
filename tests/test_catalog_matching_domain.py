from __future__ import annotations

import json
from pathlib import Path

import pytest
from runtime_test_support import graph_for, install_catalog_transport, install_metadata_transport


def test_subject_matching_and_scoring_match_genuine_old_rules() -> None:
    from ab_monitor.catalog.matching import SubjectMatchingService, score_subject
    from catalog_matching_parity_scenarios import observations

    def factory(core, provider):
        return SubjectMatchingService(provider.subject, provider.search_subject, provider.detail)
    expected = json.loads((Path(__file__).parent / 'fixtures/catalog_matching_parity_transcript.json').read_text())
    assert observations(None, factory, score_subject) == expected


def test_matching_cancelled_provider_cannot_degrade_into_another_request() -> None:
    from ab_monitor.capabilities.external import external_execution
    from ab_monitor.catalog.matching import SubjectMatchingService

    cancelled = False
    trace = []
    def check():
        if cancelled:
            raise RuntimeError('fixture execution cancelled')
    def subject(identifier, force_refresh=False):
        nonlocal cancelled
        trace.append('subject')
        cancelled = True
        raise OSError('provider interrupted')
    def search(query, force_refresh=False):
        trace.append('search')
        return {'data': []}
    def detail(identifier, force_refresh=False):
        trace.append('detail')
        return {'bangumi': {'id': 301}}
    service = SubjectMatchingService(subject, search, detail)
    with pytest.raises(RuntimeError, match='execution cancelled'), external_execution(check):
        service.choose_subject({'official_title': '星の旅', 'rss_link': 'https://mikanani.me/RSS/Bangumi?bangumiId=88'}, {}, True)
    assert trace == ['detail', 'subject']


def test_matching_checks_authority_after_a_successful_provider_return() -> None:
    from ab_monitor.capabilities.external import external_execution
    from ab_monitor.catalog.matching import SubjectMatchingService

    current = True
    def check():
        if not current:
            raise RuntimeError('fixture expired authority')
    def subject(identifier, force_refresh=False):
        nonlocal current
        current = False
        return {'id': identifier}
    def no_search(query, force_refresh=False):
        raise AssertionError('expired caller must not search')
    service = SubjectMatchingService(subject, no_search, lambda identifier, force_refresh=False: {})
    with pytest.raises(RuntimeError, match='expired authority'), external_execution(check):
        service.choose_subject({'id': 1}, {'1': 301}, False)


def test_new_matching_service_runs_in_child_without_old_modules() -> None:
    import os
    import subprocess
    import sys

    root = Path(__file__).resolve().parents[1]
    script = """
import sys
from ab_monitor.catalog.matching import SubjectMatchingService
service = SubjectMatchingService(lambda identifier, force_refresh=False: {'id': identifier}, lambda query, force_refresh=False: {}, lambda identifier, force_refresh=False: {})
assert service.choose_subject({'id': 1}, {'1': 301}, False)['subject']['id'] == 301
assert 'ab_bangumi_monitor' not in sys.modules and 'ab_monitor_legacy_core' not in sys.modules
"""
    env = dict(os.environ, PYTHONPATH=str(root / 'backend'))
    result = subprocess.run([sys.executable, '-c', script], env=env, cwd=root, text=True, capture_output=True)
    assert result.returncode == 0, result.stdout + result.stderr


def test_actual_runtime_matching_follows_rebuilt_clients_and_shared_cache(tmp_path: Path, monkeypatch) -> None:
    from ab_monitor.integrations.legacy import build_runtime
    from metadata_parity_scenarios import ScriptedOpener
    from mikan_parity_scenarios import DETAIL, Transport
    from test_metadata_callers import config_for

    monkeypatch.setenv('AB_MONITOR_BGM_RETRIES', '1')
    runtime = build_runtime(config_for(tmp_path), compatibility=False)
    try:
        service = runtime.catalog_matching
        first_metadata = graph_for(runtime).clients.metadata
        first_mikan = graph_for(runtime).clients.catalog
        before_calls = []
        install_metadata_transport(runtime, ScriptedOpener([b'{"id":301,"name":"before"}'], before_calls))
        install_catalog_transport(runtime, Transport([AssertionError('stale Mikan client must not be used')]))
        assert service.choose_subject({'id':1}, {'1':301}, True)['subject']['name'] == 'before'
        runtime.refresh_clients()
        assert graph_for(runtime).clients.metadata is not first_metadata and graph_for(runtime).clients.catalog is not first_mikan
        after_calls = []
        install_metadata_transport(runtime, ScriptedOpener([b'{"id":302,"name":"after"}'], after_calls))
        transport = Transport([DETAIL.replace('/456', '/302').encode()])
        install_catalog_transport(runtime, transport)
        ab = {'id':2, 'official_title':'Demo', 'rss_link':'https://mikanani.me/RSS/Bangumi?bangumiId=88'}
        assert service.choose_subject(ab, {}, True)['subject']['name'] == 'after'
        assert service.choose_subject(ab, {}, False)['subject']['name'] == 'after'
        assert [call['path'] for call in before_calls] == ['/v0/subjects/301']
        assert [call['path'] for call in after_calls] == ['/v0/subjects/302']
        assert len(transport.calls) == 1 and transport.calls[0][0].endswith('/Home/Bangumi/88')
        assert first_mikan.transport.calls == []
        assert runtime.repository.get_cache_entry('subjects', '302')['value']['name'] == 'after'
        search_calls = []
        install_metadata_transport(runtime, ScriptedOpener([b'{"data":[{"id":401,"name":"Query"}]}'], search_calls))
        assert service.choose_subject({'official_title':'Query'}, {}, False)['subject']['id'] == 401
        assert runtime.research.metadata.search_subject('Query')['data'][0]['id'] == 401
        assert [(call['method'], call['path'], call['body']) for call in search_calls] == [
            ('POST', '/v0/search/subjects', {'keyword':'Query', 'sort':'match', 'filter':{'type':[2]}})]
        from sqlalchemy import event
        writes = []
        def observe(connection, cursor, statement, parameters, context, executemany):
            if statement.lstrip().upper().startswith(('INSERT', 'UPDATE', 'DELETE', 'REPLACE')):
                writes.append(statement)
        event.listen(runtime.repository.engine, 'before_cursor_execute', observe)
        try:
            for _ in range(100):
                assert service.choose_subject(ab, {}, False)['subject']['name'] == 'after'
                assert service.choose_subject({'official_title':'Query'}, {}, False)['subject']['id'] == 401
        finally:
            event.remove(runtime.repository.engine, 'before_cursor_execute', observe)
        assert writes == [] and len(search_calls) == 1 and len(after_calls) == 1 and len(transport.calls) == 1
    finally:
        runtime.close()


@pytest.mark.parametrize('stage', ['detail', 'subject', 'search'])
def test_provider_interruption_is_not_returned_as_a_business_fallback(stage) -> None:
    from ab_monitor.catalog.matching import SubjectMatchingService

    trace = []
    def subject(identifier, force_refresh=False):
        trace.append('subject')
        if stage == 'subject':
            raise InterruptedError('fixture interrupted')
        return None
    def detail(identifier, force_refresh=False):
        trace.append('detail')
        if stage == 'detail':
            raise InterruptedError('fixture interrupted')
        return {'bangumi': {'id': 301}}
    def search(query, force_refresh=False):
        trace.append('search')
        raise InterruptedError('fixture interrupted')
    service = SubjectMatchingService(subject, search, detail)
    ab = {'official_title': '星の旅', 'rss_link': '' if stage == 'search' else 'https://mikanani.me/RSS/Bangumi?bangumiId=88'}
    with pytest.raises(InterruptedError, match='fixture interrupted'):
        service.choose_subject(ab, {}, True)
    assert trace == {'detail': ['detail'], 'subject': ['detail', 'subject'], 'search': ['search']}[stage]


def test_capture_tool_refuses_the_migrated_facade_instead_of_false_parity(tmp_path: Path) -> None:
    import os
    import subprocess
    import sys

    root = Path(__file__).resolve().parents[1]
    output = tmp_path / 'not-a-baseline.json'
    result = subprocess.run([sys.executable, str(root / 'tools/catalog_matching_parity_capture.py'),
                             '--source-root', str(root), '--output', str(output)],
                            env=dict(os.environ, PYTHONPATH=str(root / 'backend')), cwd=root,
                            capture_output=True, text=True)
    assert result.returncode != 0 and not output.exists()
    assert 'AssertionError' in result.stderr


def test_remote_test_snapshot_contains_the_real_capture_tool(tmp_path: Path) -> None:
    import runpy
    import tarfile

    root = Path(__file__).resolve().parents[1]
    runner = runpy.run_path(str(root / 'tools/run_remote_backend_tests.py'))
    archive_path = tmp_path / 'isolated-tests.tar.gz'
    runner['build_archive'](archive_path)
    with tarfile.open(archive_path, 'r:gz') as archive:
        tool = archive.extractfile('tools/catalog_matching_parity_capture.py')
        assert tool is not None
        assert tool.read() == (root / 'tools/catalog_matching_parity_capture.py').read_bytes()

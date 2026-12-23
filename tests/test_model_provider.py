from __future__ import annotations

import json
from pathlib import Path

import pytest
from runtime_test_support import graph_for


def test_model_requests_outputs_stream_and_failover_replay_actual_baseline() -> None:
    from ab_monitor.integrations.model_client import OpenAICompatClient
    from ab_monitor.integrations.model_trace import current_model_trace, record_model_trace
    from model_parity_scenarios import scenarios

    def factory(settings, transport):
        record_model_trace('')
        client = OpenAICompatClient(settings)
        current = client
        while current is not None:
            current.opener = transport
            current = current.fallback
        return client

    fixture = json.loads((Path(__file__).parent / 'fixtures/model_parity_transcript.json').read_text())
    assert scenarios(factory, current_model_trace) == fixture


def test_standalone_models_and_diagnostics_never_load_legacy_or_initialize_state(tmp_path: Path) -> None:
    import os
    import subprocess
    import sys

    root = Path(__file__).resolve().parents[1]
    script = '''
import inspect, sys
from pathlib import Path
from types import SimpleNamespace
from ab_monitor.integrations.legacy import configured_model, probe_ai_configuration, diagnostic_model_trace
from ab_monitor.integrations.model_client import OpenAICompatClient
from ab_monitor.integrations.model_trace import record_model_trace
config = SimpleNamespace(legacy_module=Path(sys.argv[1]) / 'nonexistent-old-core.py')
model = configured_model(config, {})
assert not model.available()
report = probe_ai_configuration(config, {}, None)
assert report['success'] is False and report['type'] == 'ValueError'
record_model_trace('fixture-model')
assert diagnostic_model_trace(config) == 'fixture-model'
assert Path(inspect.getfile(OpenAICompatClient)).resolve() == Path(sys.argv[2]).resolve()
assert 'ab_bangumi_monitor' not in sys.modules and 'ab_monitor_legacy_core' not in sys.modules
assert list(Path(sys.argv[1]).iterdir()) == []
'''
    result = subprocess.run([sys.executable, '-c', script, str(tmp_path), str(root / 'backend/ab_monitor/integrations/model_client.py')],
                            env=dict(os.environ, PYTHONPATH=os.pathsep.join([str(root / 'backend'), str(root / 'tests')])),
                            capture_output=True, text=True, timeout=20)
    assert result.returncode == 0, result.stderr


@pytest.mark.parametrize('http_error', [False, True])
def test_cancel_during_body_close_never_records_trace_or_switches_provider(http_error: bool) -> None:
    import io
    import urllib.error

    from ab_monitor.capabilities.external import external_execution
    from ab_monitor.integrations.model_client import OpenAICompatClient
    from model_parity_scenarios import completion

    canceled = False
    traces = []
    calls = []

    class Response(io.BytesIO):
        def close(self):
            nonlocal canceled
            super().close()
            canceled = True

    response = Response(completion('{"ok":true}'))

    class Transport:
        def open(self, request, *, timeout):
            calls.append(request.full_url)
            if http_error:
                raise urllib.error.HTTPError(request.full_url, 401, 'fixture', {}, response)
            return response

    client = OpenAICompatClient({'ai': {'enabled': True, 'api_key': 'fixture-key', 'fallback_enabled': True,
                                     'fallback_base_url': 'https://backup.example.test', 'fallback_api_key': 'fixture-backup'}}, trace=traces.append)
    client.opener = Transport()
    client.fallback.opener = Transport()

    def check():
        if canceled:
            raise InterruptedError('lost execution on close')

    with external_execution(check):
        try:
            with pytest.raises(InterruptedError):
                client.chat_json([])
        finally:
            canceled = False
    assert response.closed and len(calls) == 1 and traces == []


def test_explicit_routes_follow_each_provider_and_never_try_direct_on_failure() -> None:
    from ab_monitor.integrations.model_client import OpenAICompatClient
    from model_parity_scenarios import Transport, completion

    resolved = []
    transports = {'https://first.example.test/v1': Transport([TimeoutError('fixture')]),
                  'https://second.example.test/v1': Transport([completion('{"ok":true}')])}

    class Routes:
        def resolve(self, url, enabled):
            resolved.append((url, enabled))
            return 'http://selected-proxy.example.test:8888', transports[url]

    class RejectDirect:
        def open(self, *args, **kwargs):
            pytest.fail('privacy boundary escaped to direct transport')

    client = OpenAICompatClient({'ai': {'providers': [
        {'enabled': True, 'base_url': 'https://first.example.test/v1', 'api_key': 'fixture-1', 'model': 'first', 'use_proxy': True},
        {'enabled': True, 'base_url': 'https://second.example.test/v1', 'api_key': 'fixture-2', 'model': 'second', 'use_proxy': False},
    ]}}, routes=Routes())
    client.direct_opener = client.fallback.direct_opener = RejectDirect()
    assert client.chat_json([]) == {'ok': True}
    assert sorted(resolved) == [('https://first.example.test/v1', True), ('https://second.example.test/v1', False)]
    assert all(len(value.calls) == 1 for value in transports.values())
    assert client.proxy == client.fallback.proxy == 'http://selected-proxy.example.test:8888'


def test_trace_write_rejected_by_lease_commit_and_thread_contexts_are_isolated() -> None:
    from concurrent.futures import ThreadPoolExecutor
    from threading import Barrier

    from ab_monitor.capabilities.external import external_execution
    from ab_monitor.integrations.model_client import OpenAICompatClient
    from ab_monitor.integrations.model_trace import current_model_trace, record_model_trace
    from model_parity_scenarios import Transport, completion

    record_model_trace('previous')
    client = OpenAICompatClient({'ai': {'enabled': True, 'api_key': 'fixture-key', 'model': 'new'}})
    client.opener = Transport([completion('{"ok":true}')])

    def reject(callback):
        raise InterruptedError('lease replaced')

    with external_execution(lambda: None, reject), pytest.raises(InterruptedError):
        client.chat_json([])
    assert current_model_trace() == 'previous'
    barrier = Barrier(2)

    def run(name):
        isolated = OpenAICompatClient({'ai': {'enabled': True, 'api_key': 'fixture-key', 'model': name}})
        isolated.opener = Transport([completion('{"ok":true}')])
        isolated.chat_json([])
        barrier.wait(timeout=5)
        return current_model_trace()

    with ThreadPoolExecutor(max_workers=2) as pool:
        assert list(pool.map(run, ['first', 'second'])) == ['first', 'second']
    assert current_model_trace() == 'previous'


def test_stream_cancel_from_callback_stops_without_more_deltas_or_nonstream_retry() -> None:
    from ab_monitor.capabilities.external import external_execution
    from ab_monitor.integrations.model_client import OpenAICompatClient
    from model_parity_scenarios import Transport, event

    canceled = False
    deltas = []
    transport = Transport([event({'content': 'one'}) + event({'content': 'two'})])
    client = OpenAICompatClient({'ai': {'enabled': True, 'api_key': 'fixture-key'}})
    client.opener = transport

    def check():
        if canceled:
            raise InterruptedError('canceled stream')

    def delta(value):
        nonlocal canceled
        deltas.append(value)
        canceled = True

    with external_execution(check):
        try:
            with pytest.raises(InterruptedError):
                client.chat_tools_stream([], on_delta=delta)
        finally:
            canceled = False
    assert deltas == ['one'] and len(transport.calls) == 1


def test_runtime_model_uses_current_settings_routes_and_shared_trace(tmp_path: Path, monkeypatch) -> None:
    from ab_monitor.integrations.model_client import OpenAICompatClient
    from ab_monitor.runtime import factory as composition
    from model_parity_scenarios import Transport, completion
    from test_modern_architecture import config_for

    monkeypatch.setenv('AB_MONITOR_AB_CONFIG', str(tmp_path / 'missing-fixture-config.json'))
    runtime = composition.build_runtime(config_for(tmp_path), compatibility=False)
    runtime.configuration.patch_services({'outbound_proxy_config': {
        'enabled': True, 'host': '127.0.0.1', 'port': 8888}})
    transports = []
    routes = []

    def transport(settings, purpose, *, ai_proxy_enabled):
        routes.append((purpose, ai_proxy_enabled))
        value = Transport([completion('{"ok":true}')])
        transports.append(value)
        return value

    monkeypatch.setattr(composition, 'build_purpose_opener', transport)
    assert not hasattr(runtime, '_monitor')
    try:
        for name, use in [('first', True), ('second', False)]:
            graph_for(runtime).app_settings.update_from_payload({'ai': {'providers': [
                {'enabled': True, 'api_key': 'fixture-key', 'model': name,
                 'base_url': 'https://model.example.test/v1', 'use_proxy': use}]}})
            model = runtime.research.model()
            assert model.model == name
            assert model.chat_json([]) == {'ok': True}
            assert runtime.research.model_trace() == name
            assert transports[-1].calls[-1]['body']['model'] == name
        assert routes == [('ai_model', True), ('ai_model', False)]
        assert OpenAICompatClient.__module__ == 'ab_monitor.integrations.model_client'
    finally:
        runtime.close()


def test_standalone_port_preserves_lease_commit_context(monkeypatch) -> None:
    from types import SimpleNamespace

    from ab_monitor.capabilities.external import external_execution
    from ab_monitor.runtime import model as composition
    from model_parity_scenarios import Transport, completion

    traces = []
    committed = []
    original = composition.OpenAICompatClient

    def factory(settings, proxy=None):
        client = original(settings, proxy=proxy, trace=traces.append)
        client.opener = Transport([completion('{"ok":true}')])
        return client

    monkeypatch.setattr(composition, 'OpenAICompatClient', factory)
    model = composition.configured_model(SimpleNamespace(), {'enabled': True, 'api_key': 'fixture-key', 'model': 'fixture-model'})

    def reject(callback):
        committed.append('rejected')
        raise InterruptedError('lease replaced')

    with external_execution(lambda: None, reject), pytest.raises(InterruptedError):
        model.chat_json([])
    assert traces == [] and committed == ['rejected']


@pytest.mark.parametrize('model,low_effort', [('glm-5.3-flash', True), ('glm-4.7', False)])
def test_forced_thinking_glm_json_requests_budget_headroom(model: str, low_effort: bool) -> None:
    from ab_monitor.integrations.model_client import OpenAICompatClient
    from model_parity_scenarios import Transport, completion

    transport = Transport([completion('{"ok":true}')])
    client = OpenAICompatClient({'ai': {'enabled': True, 'api_key': 'fixture-key',
                                        'base_url': 'https://open.bigmodel.cn/api/paas/v4', 'model': model}})
    client.opener = transport
    assert client.chat_json([{'role': 'user', 'content': 'x'}], max_tokens=4_880) == {'ok': True}
    body = transport.calls[0]['body']
    assert ('reasoning_effort' in body) is low_effort
    if low_effort:
        assert body['reasoning_effort'] == 'low'
    assert not body.get('thinking')
    assert body['max_tokens'] >= 8_000 and body['max_tokens'] > 4_880
    assert 'response_format' not in body


@pytest.mark.parametrize('model,low_effort', [('glm-5.3-flash', True), ('glm-4.7', False)])
def test_forced_thinking_glm_with_explicit_thinking_still_reserves_budget(model: str, low_effort: bool) -> None:
    from ab_monitor.integrations.model_client import OpenAICompatClient
    from model_parity_scenarios import Transport, completion

    transport = Transport([completion('{"ok":true}')])
    client = OpenAICompatClient({'ai': {'enabled': True, 'api_key': 'fixture-key',
                                        'base_url': 'https://open.bigmodel.cn/api/paas/v4', 'model': model}})
    client.opener = transport
    # 意图解析显式 enable_thinking=True; 强制思考模型不能再发 enable_thinking,
    # 否则会以 max effort 吃光 600*6 额度并返回空正文。
    assert client.chat_json([{'role': 'user', 'content': 'x'}], max_tokens=600,
                            enable_thinking=True) == {'ok': True}
    body = transport.calls[0]['body']
    assert 'enable_thinking' not in body
    assert ('reasoning_effort' in body) is low_effort
    if low_effort:
        assert body['reasoning_effort'] == 'low'
    assert body['max_tokens'] >= 8_000


@pytest.mark.parametrize('model,low_effort', [('glm-5.3-flash', True), ('glm-4.7', False)])
def test_forced_thinking_glm_tool_rounds_use_low_effort(model: str, low_effort: bool) -> None:
    from ab_monitor.integrations.model_client import OpenAICompatClient
    from model_parity_scenarios import Transport, completion

    transport = Transport([completion(None, tool_calls=[{
        'id': 'call-1', 'type': 'function', 'function': {'name': 'find', 'arguments': '{}'},
    }])])
    client = OpenAICompatClient({'ai': {'enabled': True, 'api_key': 'fixture-key',
                                        'base_url': 'https://open.bigmodel.cn/api/paas/v4', 'model': model}})
    client.opener = transport
    message = client.chat_tools(
        [{'role': 'user', 'content': 'x'}],
        tools=[{'type': 'function', 'function': {'name': 'find'}}],
        max_tokens=1_400, enable_thinking=True,
    )
    assert message.get('tool_calls')
    body = transport.calls[0]['body']
    assert 'enable_thinking' not in body
    assert ('reasoning_effort' in body) is low_effort
    if low_effort:
        assert body['reasoning_effort'] == 'low'
    assert body['max_tokens'] >= 8_000


def test_forced_thinking_glm_streaming_tool_rounds_use_low_effort() -> None:
    from ab_monitor.integrations.model_client import OpenAICompatClient
    from model_parity_scenarios import Transport, event

    transport = Transport([event({'content': 'hello'}) + b'data: [DONE]\n\n'])
    client = OpenAICompatClient({'ai': {'enabled': True, 'api_key': 'fixture-key',
                                        'base_url': 'https://open.bigmodel.cn/api/paas/v4',
                                        'model': 'glm-5.3-flash'}})
    client.opener = transport
    message = client.chat_tools_stream(
        [{'role': 'user', 'content': 'x'}],
        tools=[{'type': 'function', 'function': {'name': 'find'}}],
        max_tokens=1_400, enable_thinking=True,
    )
    assert message.get('content') == 'hello'
    body = transport.calls[0]['body']
    assert 'enable_thinking' not in body
    assert body['reasoning_effort'] == 'low'
    assert body['max_tokens'] >= 8_000
    assert body['stream'] is True


def test_forced_thinking_glm_drops_rejected_reasoning_effort_and_retries() -> None:
    import io
    import urllib.error

    from ab_monitor.integrations.model_client import OpenAICompatClient
    from model_parity_scenarios import Transport, completion

    transport = Transport([
        urllib.error.HTTPError('https://open.bigmodel.cn/api/paas/v4/chat/completions', 400,
                               'fixture', {}, io.BytesIO(b'reasoning_effort is not supported')),
        completion('{"ok":true}'),
    ])
    client = OpenAICompatClient({'ai': {'enabled': True, 'api_key': 'fixture-key',
                                        'base_url': 'https://open.bigmodel.cn/api/paas/v4',
                                        'model': 'glm-5.3-flash'}})
    client.opener = transport
    assert client.chat_json([{'role': 'user', 'content': 'x'}], max_tokens=900) == {'ok': True}
    assert 'reasoning_effort' in transport.calls[0]['body']
    assert 'reasoning_effort' not in transport.calls[1]['body']
    assert transport.calls[1]['body']['max_tokens'] >= 8_000


def test_regular_json_model_keeps_requested_budget() -> None:
    from ab_monitor.integrations.model_client import OpenAICompatClient
    from model_parity_scenarios import Transport, completion

    transport = Transport([completion('{"ok":true}')])
    client = OpenAICompatClient({'ai': {'enabled': True, 'api_key': 'fixture-key',
                                        'base_url': 'https://primary.example.test/v1',
                                        'model': 'primary-model'}})
    client.opener = transport
    assert client.chat_json([{'role': 'user', 'content': 'x'}], max_tokens=900) == {'ok': True}
    body = transport.calls[0]['body']
    assert 'reasoning_effort' not in body and 'thinking' not in body
    assert body['max_tokens'] == 900

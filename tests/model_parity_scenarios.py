"""Model provider inputs and transcript I/O, with no real model or proxy calls."""
from __future__ import annotations

import io
import json
import urllib.error
from typing import Any


def completion(content: Any, finish='stop', **fields) -> bytes:
    return json.dumps({'choices': [{'message': {'content': content, **fields}, 'finish_reason': finish}]}, ensure_ascii=False).encode()


def event(delta: dict[str, Any]) -> bytes:
    return b'data: ' + json.dumps({'choices': [{'delta': delta}]}, ensure_ascii=False).encode() + b'\n\n'


class Transport:
    def __init__(self, replies: list[bytes | Exception]) -> None:
        self.replies = list(replies)
        self.calls = []

    def open(self, request, *, timeout):
        self.calls.append({'url': request.full_url, 'method': request.get_method(), 'headers': dict(request.header_items()),
                           'body': json.loads(request.data), 'timeout': timeout})
        reply = self.replies.pop(0)
        if isinstance(reply, Exception):
            raise reply
        return io.BytesIO(reply)


def scenarios(factory, trace) -> dict[str, Any]:
    names = ['json', 'thinking', 'glm', 'search_dashscope', 'temperature_rejected', 'response_format_rejected',
             'search_rejected', 'thinking_rejected', 'no_choices', 'not_object', 'invalid_json', 'content_list',
             'empty_then_no_format', 'length_retry', 'json_fences', 'json_prefix', 'parse_empty', 'parse_array',
             'parse_invalid', 'test_chat', 'test_reasoning', 'test_finish', 'http_redacted', 'timeout',
             'fallback_timeout', 'fallback_401', 'fallback_no_400', 'providers_chain', 'disabled', 'invalid_url',
             'tools', 'tools_list_content', 'tools_length_retry', 'stream', 'stream_reasoning', 'stream_tools',
             'stream_noise', 'stream_empty', 'stream_timeout_fallback', 'stream_callback_error']
    results = {}
    for name in names:
        settings: dict[str, Any] = {'ai': {'enabled': True, 'base_url': 'https://primary.example.test/v1',
                                         'model': 'primary-model', 'api_key': 'fixture-model-key'}}
        ai = settings['ai']
        messages = [{'role': 'user', 'content': '示例'}]
        kwargs = {}
        replies: list[bytes | Exception] = [completion('{"answer":"示例"}')]
        method = 'chat_json'
        if name == 'thinking':
            kwargs = {'enable_thinking': True}
        if name == 'glm':
            ai['model'] = 'glm-fixture'
        if name == 'search_dashscope':
            ai['base_url'] = 'https://dashscope.aliyuncs.com/compatible-mode/v1'
            kwargs = {'enable_search': True}
        if name.endswith('_rejected'):
            field = {'temperature_rejected': 'temperature', 'response_format_rejected': 'response_format',
                     'search_rejected': 'enable_search', 'thinking_rejected': 'enable_thinking'}[name]
            kwargs = {'enable_search': name == 'search_rejected', 'enable_thinking': name == 'thinking_rejected'}
            replies = [urllib.error.HTTPError('https://primary.example.test', 400, 'fixture', {}, io.BytesIO(field.encode())), completion('{"answer":"示例"}')]
        if name == 'no_choices':
            replies = [b'{}']
        if name == 'not_object':
            replies = [b'[]']
        if name == 'invalid_json':
            replies = [b'not-json']
        if name == 'content_list':
            replies = [completion([{'text': '{"answer":'}, {'content': '"示例"}'}])]
        if name == 'empty_then_no_format':
            replies = [completion(''), completion('{"answer":"示例"}')]
        if name == 'length_retry':
            ai['model'] = 'glm-fixture'
            replies = [completion('', 'length'), completion('{"answer":"示例"}')]
        if name.startswith('json_') or name.startswith('parse_'):
            method = 'parse_json_content'
        if name.startswith('test_'):
            method = 'test_chat'
            replies = [completion('pong')]
            if name == 'test_reasoning':
                replies = [completion('', reasoning_content='reasoning-fixture')]
            if name == 'test_finish':
                replies = [completion('', 'length')]
        if name == 'http_redacted':
            replies = [urllib.error.HTTPError('https://primary.example.test', 401, 'fixture', {}, io.BytesIO(b'private-fixture-account'))]
        if name == 'timeout':
            replies = [TimeoutError('fixture-timeout')]
        if name.startswith('fallback_'):
            ai.update(fallback_enabled=True, fallback_base_url='https://backup.example.test/v1',
                      fallback_model='backup-model', fallback_api_key='backup-fixture-key')
            first: Exception = TimeoutError('fixture-timeout') if name == 'fallback_timeout' else urllib.error.HTTPError('https://primary.example.test', 400 if name == 'fallback_no_400' else 401, 'fixture', {}, io.BytesIO(b'fixture'))
            replies = [first, completion('{"answer":"备用"}')]
        if name == 'providers_chain':
            ai['providers'] = [{'enabled': False, 'base_url': 'https://disabled.example.test', 'api_key': 'disabled-fixture-key'},
                               {'base_url': 'https://one.example.test/v1', 'model': 'one', 'api_key': 'one-fixture-key'},
                               {'base_url': 'https://two.example.test/v1', 'model': 'two', 'api_key': 'two-fixture-key'},
                               {'base_url': 'https://three.example.test/v1', 'model': 'three', 'api_key': 'three-fixture-key'}]
            replies = [TimeoutError('first-timeout'), TimeoutError('second-timeout'), completion('{"answer":"第三"}')]
        if name == 'disabled':
            ai['enabled'] = False
        if name == 'invalid_url':
            ai['base_url'] = 'file:///fixture'
        if name.startswith('tools'):
            method = 'chat_tools'
            replies = [completion(None, tool_calls=[{'id': 'fixture-call', 'type': 'function', 'function': {'name': 'find', 'arguments': '{}'}}])]
            if name == 'tools_list_content':
                replies = [completion([{'text': 'hello'}, ' fixture'])]
            if name == 'tools_length_retry':
                replies = [completion('', 'length'), completion('after-retry')]
        if name.startswith('stream'):
            method = 'chat_tools_stream'
            replies = [event({'content': 'hel'}) + event({'content': 'lo'}) + b'data: [DONE]\n\n']
            if name == 'stream_reasoning':
                replies = [event({'reasoning_content': 'reason'}) + event({'content': 'answer'})]
            if name == 'stream_tools':
                replies = [event({'tool_calls': [{'index': 1, 'id': 'call-1', 'function': {'name': 'find', 'arguments': '{'}}]}) +
                           event({'tool_calls': [{'index': 1, 'function': {'arguments': '"x":1}'}}]})]
            if name == 'stream_noise':
                replies = [b':keepalive\n\nevent:chunk\ndata:bad-json\ndata:{}\n' + event({'content': 'answer'})]
            if name == 'stream_empty':
                replies = [b'data: [DONE]\n']
            if name == 'stream_timeout_fallback':
                replies = [TimeoutError('stream-timeout'), completion('fallback-answer')]
        transport = Transport(replies)
        client = factory(settings, transport)
        deltas = []

        def delta(value, *, emitted=deltas, scenario=name):
            emitted.append(value)
            if scenario == 'stream_callback_error':
                raise ValueError('fixture callback error')

        try:
            if method == 'parse_json_content':
                content = {'json_fences': '```json\n{"a":1}\n```', 'json_prefix': 'prefix {"a":1} suffix',
                           'parse_empty': '', 'parse_array': '[]', 'parse_invalid': 'not-json'}[name]
                value = client.parse_json_content(content)
            elif method == 'test_chat':
                value = client.test_chat()
            elif method == 'chat_tools_stream':
                value = client.chat_tools_stream(messages, tools=[{'type': 'function', 'function': {'name': 'find'}}], on_delta=delta)
            elif method == 'chat_tools':
                value = client.chat_tools(messages, tools=[{'type': 'function', 'function': {'name': 'find'}}], max_tokens=600)
            else:
                value = client.chat_json(messages, max_tokens=600, **kwargs)
        except Exception as exc:
            value = {'type': type(exc).__name__, 'message': str(exc)}
        results[name] = {'result': value, 'requests': transport.calls, 'deltas': deltas, 'trace': trace(), 'model': client.model}
    return results

"""Header timing must separate selection delay from media body transfer."""
import hashlib
import json
import logging
from concurrent.futures import ThreadPoolExecutor
from contextvars import copy_context
from threading import Barrier

import pytest
from ab_monitor.playback.request_timing import playback_headers_ready, playback_stage, playback_trace


def records(caplog):
    return [json.loads(r.message) for r in caplog.records if r.name == 'uvicorn.error.playback_timing']


def test_headers_publish_before_body_and_untrusted_request_id_is_only_hashed(caplog):
    with caplog.at_level(logging.INFO, logger='uvicorn.error.playback_timing'), playback_trace('Bearer private-request-id'):
        with playback_stage('catalog_item'):
            pass
        playback_headers_ready()
        assert len(records(caplog)) == 1
        with playback_stage('file_candidates'):
            pass  # A closed record must not absorb body/background work.
    result = records(caplog)
    assert len(result) == 1 and result[0]['outcome'] == 'headers-ready'
    assert [s['stage'] for s in result[0]['stages']] == ['catalog_item']
    assert result[0]['request_id_hash'] == hashlib.sha256(b'Bearer private-request-id').hexdigest()
    assert 'private-request-id' not in caplog.text


def test_failure_propagates_and_next_request_has_independent_timing(caplog):
    with caplog.at_level(logging.INFO, logger='uvicorn.error.playback_timing'):
        with pytest.raises(FileNotFoundError, match='original media failure'), playback_trace('first'), playback_stage('catalog_item'):
            raise FileNotFoundError('original media failure')
        with playback_trace('second'):
            playback_headers_ready()
    first, second = records(caplog)
    assert first['outcome'] == 'error' and first['stages'][0]['outcome'] == 'error'
    assert second['outcome'] == 'headers-ready' and second['stages'] == []
    assert 'original media failure' not in caplog.text


def test_inactive_stages_do_not_log_and_logger_failure_cannot_fail_playback(caplog, monkeypatch):
    from ab_monitor.playback import request_timing
    with playback_stage('catalog_item'):
        pass
    assert records(caplog) == []
    monkeypatch.setattr(request_timing.LOG, 'info', lambda *_args: (_ for _ in ()).throw(RuntimeError('logger failed')))
    with playback_trace('third'):
        playback_headers_ready()


def test_parallel_request_contexts_do_not_share_stages_or_ids(caplog):
    barrier = Barrier(2)
    def read(identity):
        with playback_trace(identity):
            with playback_stage('catalog_item'):
                barrier.wait(2)
            playback_headers_ready()
    with caplog.at_level(logging.INFO, logger='uvicorn.error.playback_timing'), ThreadPoolExecutor(2) as pool:
        list(pool.map(read, ['fourth', 'fifth']))
    result = records(caplog)
    assert len(result) == 2
    assert {r['request_id_hash'] for r in result} == {hashlib.sha256(x.encode()).hexdigest() for x in ['fourth', 'fifth']}
    assert all(len(r['stages']) == 1 for r in result)


def test_background_refresh_inheriting_context_cannot_change_the_foreground_record(caplog):
    def background():
        with playback_stage('projection_build'):
            pass
        playback_headers_ready(404)
    with caplog.at_level(logging.INFO, logger='uvicorn.error.playback_timing'), playback_trace('sixth'):
        inherited = copy_context()
        with ThreadPoolExecutor(1) as pool:
            pool.submit(inherited.run, background).result(2)
        assert records(caplog) == [], 'background refresh published the foreground request before its headers'
        playback_headers_ready(206)
    result = records(caplog)
    assert len(result) == 1 and result[0]['status_code'] == 206 and result[0]['stages'] == []

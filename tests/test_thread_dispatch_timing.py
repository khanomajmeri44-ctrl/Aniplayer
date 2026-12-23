"""Dispatch observations distinguish queued work without owning new executors."""
import asyncio
import json
import logging
import threading
from concurrent.futures import ThreadPoolExecutor

import pytest
from ab_monitor.capabilities.thread_timing import observed_thread


def test_real_executor_queue_is_distinct_from_execution_and_context_is_preserved():
    from contextvars import ContextVar
    context = ContextVar('fixture', default='missing')
    occupied, release = threading.Event(), threading.Event()
    metrics = {}

    async def run():
        loop = asyncio.get_running_loop()
        loop.set_default_executor(ThreadPoolExecutor(1))
        blocker = loop.run_in_executor(None, lambda: (occupied.set(), release.wait(2)))
        assert occupied.wait(1)
        context.set('owned')
        task = asyncio.create_task(observed_thread(lambda: context.get(), metrics))
        # Establish that the task has submitted work before releasing the queue.
        await asyncio.sleep(0.06)
        release.set()
        assert await task == 'owned'
        await blocker

    asyncio.run(run())
    assert metrics['queue_ms'] >= 40
    assert 0 <= metrics['work_ms'] < metrics['queue_ms']


def test_worker_exception_identity_and_completed_work_observations_survive():
    metrics = {}
    error = ValueError('private fixture failure')
    def fail():
        raise error
    with pytest.raises(ValueError) as raised:
        asyncio.run(observed_thread(fail, metrics))
    assert raised.value is error
    assert metrics['queue_ms'] >= 0 and metrics['work_ms'] >= 0
    assert set(metrics) == {'queue_ms', 'work_ms'}


def test_cancelled_queued_task_does_not_start_or_add_execution_observations():
    occupied, release, executed = threading.Event(), threading.Event(), threading.Event()
    metrics = {}
    async def run():
        loop = asyncio.get_running_loop()
        loop.set_default_executor(ThreadPoolExecutor(1))
        blocker = loop.run_in_executor(None, lambda: (occupied.set(), release.wait(2)))
        assert occupied.wait(1)
        task = asyncio.create_task(observed_thread(executed.set, metrics))
        await asyncio.sleep(0)
        task.cancel()
        with pytest.raises(asyncio.CancelledError):
            await task
        release.set()
        await blocker
    asyncio.run(run())
    assert not executed.is_set() and metrics == {}


def test_cancelled_active_worker_cannot_mutate_published_foreground_trace(caplog):
    from ab_monitor.danmaku_timing import danmaku_trace, measure
    release, finished = threading.Event(), threading.Event()
    caplog.set_level(logging.INFO, logger='uvicorn.error.danmaku_timing')
    messages = []

    async def run():
        loop = asyncio.get_running_loop()
        started = asyncio.Event()

        def operation():
            loop.call_soon_threadsafe(started.set)
            try:
                assert release.wait(2)
            finally:
                finished.set()

        async def request():
            with measure('head_hash') as observations:
                await observed_thread(operation, observations)

        try:
            with danmaku_trace():
                task = asyncio.create_task(request())
                await asyncio.wait_for(started.wait(), 1)
                task.cancel()
                with pytest.raises(asyncio.CancelledError):
                    await task
                assert not finished.is_set()
            messages.extend(record.getMessage() for record in caplog.records
                            if record.name == 'uvicorn.error.danmaku_timing')
        finally:
            release.set()
        assert await asyncio.to_thread(finished.wait, 1)

    asyncio.run(run())
    assert messages == [record.getMessage() for record in caplog.records
                        if record.name == 'uvicorn.error.danmaku_timing']
    summary, = [json.loads(message) for message in messages]
    stage, = summary['stages']
    assert stage['outcome'] == 'cancelled'
    assert 'queue_ms' in stage and 'work_ms' not in stage

from __future__ import annotations

import importlib.util
import json
import os
import subprocess
import sys
from pathlib import Path

import pytest
from runtime_test_support import graph_for, install_catalog_transport


def make_service(tmp_path, cache, transport, metadata):
    from ab_monitor.images.gate import MikanRequestGate
    from ab_monitor.images.ports import ContextImageExecution
    from ab_monitor.images.service import ImageAssetService
    from ab_monitor.mikan.service import MikanCatalogService
    from mikan_parity_scenarios import Clock, configuration

    config = configuration(tmp_path)
    execution = ContextImageExecution()
    gate = MikanRequestGate(execution=execution, clock=Clock(), interval=0)
    images = ImageAssetService(configuration=config, transport=transport, gate_provider=lambda: gate, execution=execution)
    return MikanCatalogService(configuration=config, cache=cache, transport=transport,
                               metadata=metadata, images=images, gate=gate, execution=execution, clock=Clock())


def test_standalone_process_replays_mikan_without_loading_old_core(tmp_path: Path) -> None:
    script = """
import sys
from pathlib import Path
from test_mikan_domain import test_mikan_rules_execute_without_loading_legacy_and_replay_frozen_behavior
test_mikan_rules_execute_without_loading_legacy_and_replay_frozen_behavior(Path(sys.argv[1]))
assert 'ab_bangumi_monitor' not in sys.modules
assert 'ab_monitor_legacy_core' not in sys.modules
from ab_monitor.mikan.service import MikanCatalogService
import inspect
assert Path(inspect.getfile(MikanCatalogService)).resolve() == Path(sys.argv[2]).resolve()
"""
    env = os.environ.copy()
    root = Path(__file__).resolve().parents[1]
    env["PYTHONPATH"] = os.pathsep.join([str(root / "backend"), str(root / "tests")])
    result = subprocess.run([sys.executable, "-c", script, str(tmp_path), str(root / "backend/ab_monitor/mikan/service.py")], env=env,
                            capture_output=True, text=True, timeout=20)
    assert result.returncode == 0, result.stderr


def test_commit_fence_cannot_write_calendar_cache_after_execution_loss(tmp_path: Path) -> None:
    from ab_monitor.capabilities.external import external_execution
    from mikan_parity_scenarios import HOME, Cache, Metadata, Transport

    cache = Cache()
    service = make_service(tmp_path, cache, Transport([HOME.encode()]), Metadata())

    def lost(callback):
        raise InterruptedError("lost execution token")

    with external_execution(lambda: None, lost), pytest.raises(InterruptedError):
        service.calendar()
    assert cache.rows == {}
    assert cache.writes == []


def test_cancel_during_response_read_never_returns_stale_or_writes_cache(tmp_path: Path) -> None:
    import io

    from ab_monitor.capabilities.external import external_execution
    from mikan_parity_scenarios import HOME, Cache, Metadata

    canceled = False

    class Response(io.BytesIO):
        def read(self, *args):
            nonlocal canceled
            canceled = True
            return super().read(*args)

    class Transport:
        def open(self, request, *, timeout):
            return Response(HOME.encode())

    def check():
        if canceled:
            raise InterruptedError("canceled")

    cache = Cache()
    cache.seed("mikan_calendar", "home", {"days": {}}, age=1000)
    original = dict(cache.rows)
    service = make_service(tmp_path, cache, Transport(), Metadata())
    with pytest.raises(InterruptedError), external_execution(check):
        service.calendar()
    assert cache.rows == original
    assert cache.writes == []


def test_stable_calendar_cache_reads_do_not_write_or_fetch(tmp_path: Path) -> None:
    from mikan_parity_scenarios import Cache, Metadata, Transport

    cache = Cache()
    cache.seed("mikan_calendar", "home", {"days": {"Fri": [{"id": 123, "title": "Demo"}]}})
    transport = Transport([])
    service = make_service(tmp_path, cache, transport, Metadata())
    for _ in range(100):
        assert service.calendar(day="Fri")["count"] == 1
    assert transport.calls == []
    assert cache.writes == []


@pytest.mark.parametrize("operation", ["calendar", "search", "detail", "prefetch_cards", "prefetch_calendar_assets"])
def test_canceled_domain_call_checks_execution_even_on_cached_or_empty_inputs(tmp_path: Path, operation: str) -> None:
    from mikan_parity_scenarios import Cache, Metadata, Transport

    cache = Cache()
    cache.seed("mikan_calendar", "home", {"days": {}})
    cache.seed("mikan_search", "Demo", {"items": [{"id": 123}]})
    cache.seed("mikan_detail", "123", {"id": 123})
    service = make_service(tmp_path, cache, Transport([]), Metadata())

    def canceled():
        raise InterruptedError("already canceled")

    service.execution.checkpoint = canceled
    with pytest.raises(InterruptedError):
        if operation == "search":
            service.search("Demo")
        elif operation == "detail":
            service.detail(123)
        elif operation == "prefetch_cards":
            service.prefetch_cards([])
        else:
            getattr(service, operation)()
    assert cache.writes == []

def test_mikan_rules_execute_without_loading_legacy_and_replay_frozen_behavior(tmp_path: Path) -> None:
    # Catches leaving all catalog/search/HTML rules in the old core behind a wrapper.
    assert importlib.util.find_spec("ab_monitor.mikan") is not None, "Mikan rules still belong to the legacy core"
    from ab_monitor.images.gate import MikanRequestGate
    from ab_monitor.images.ports import ContextImageExecution
    from ab_monitor.images.service import ImageAssetService
    from ab_monitor.mikan.service import MikanCatalogService
    from mikan_parity_scenarios import Clock, configuration, scenarios

    def factory(cache, transport, metadata):
        config = configuration(tmp_path)
        execution = ContextImageExecution()
        gate = MikanRequestGate(execution=execution, clock=Clock(), interval=0)
        images = ImageAssetService(configuration=config, transport=transport, gate_provider=lambda: gate, execution=execution)
        return MikanCatalogService(configuration=config, cache=cache, transport=transport,
                                   metadata=metadata, images=images, gate=gate, execution=execution, clock=Clock())

    expected = json.loads((Path(__file__).parent / "fixtures/mikan_parity_transcript.json").read_text())
    assert scenarios(factory) == expected


def test_mikan_generated_timestamp_preserves_local_timezone() -> None:
    script = """
import time
time.tzset()
from ab_monitor.mikan.ports import SystemClock
assert SystemClock().iso().endswith('+08:00')
"""
    env = os.environ.copy()
    env["TZ"] = "Etc/GMT-8"
    result = subprocess.run([sys.executable, "-c", script], env=env, capture_output=True, text=True)
    assert result.returncode == 0, result.stderr


def test_actual_runtime_search_bypasses_old_catalog_method(tmp_path: Path) -> None:
    from ab_monitor.integrations.legacy import build_runtime
    from mikan_parity_scenarios import CARD, Transport
    from test_modern_architecture import config_for

    runtime = build_runtime(config_for(tmp_path), compatibility=False)
    try:
        assert not hasattr(runtime, "_monitor")
        assert type(graph_for(runtime).clients.catalog).__module__ == "ab_monitor.mikan.service"
        install_catalog_transport(runtime, Transport([CARD.encode()]))
        graph_for(runtime).clients.gate.interval = 0
        result = runtime.research.metadata.search_mikan("Demo")
        assert result["items"][0]["id"] == 123
        assert graph_for(runtime).clients.catalog.gate is runtime.images.gate_provider()
    finally:
        runtime.close()


def test_shared_service_keeps_execution_context_local_to_each_thread(tmp_path: Path) -> None:
    from concurrent.futures import ThreadPoolExecutor
    from threading import Barrier

    from ab_monitor.capabilities.external import external_execution
    from mikan_parity_scenarios import Cache, Metadata, Transport

    cache = Cache()
    cache.seed('mikan_calendar', 'home', {'days': {}})
    service = make_service(tmp_path, cache, Transport([]), Metadata())
    barrier = Barrier(2)

    def run(canceled: bool) -> str:
        armed = False

        def check():
            if canceled and armed:
                raise InterruptedError('this thread canceled')
        if canceled:
            with external_execution(check):
                barrier.wait(timeout=5)
                armed = True
                try:
                    with pytest.raises(InterruptedError):
                        service.calendar()
                finally:
                    armed = False
            return 'canceled'
        with external_execution(check):
            barrier.wait(timeout=5)
            assert service.calendar()['ok']
        return 'succeeded'

    with ThreadPoolExecutor(max_workers=2) as pool:
        assert list(pool.map(run, [True, False])) == ['canceled', 'succeeded']
    assert cache.writes == []


def test_runtime_rebuild_follows_new_catalog_and_reads_historical_sqlite_cache(tmp_path: Path) -> None:
    import time

    from ab_monitor.integrations.legacy import build_runtime
    from mikan_parity_scenarios import CARD, Transport
    from test_modern_architecture import config_for

    runtime = build_runtime(config_for(tmp_path), compatibility=False)
    try:
        repository = runtime.repository
        repository.set_cache('mikan_search', 'Historical', {'query': 'Historical', 'items': [{'id': 321, 'title': 'Old'}]}, ts=time.time())
        repository.set_cache('unrelated', 'keep', {'value': 'unchanged'})
        before = repository.get_cache_entry('mikan_search', 'Historical')
        old = graph_for(runtime).clients.catalog
        old.transport.open = lambda *args, **kwargs: pytest.fail('cached read made a request')
        for _ in range(20):
            assert runtime.research.metadata.search_mikan('Historical')['items'][0]['id'] == 321
        assert repository.get_cache_entry('mikan_search', 'Historical') == before
        runtime.refresh_clients()
        current = graph_for(runtime).clients.catalog
        assert current is not old
        replacement = Transport([CARD.encode()])
        install_catalog_transport(runtime, replacement)
        graph_for(runtime).clients.gate.interval = 0
        assert runtime.research.metadata.search_mikan('Rebuilt')['items'][0]['id'] == 123
        assert len(replacement.calls) == 1
        assert current.gate is runtime.images.gate_provider()
        assert repository.get_cache_entry('unrelated', 'keep')['value'] == {'value': 'unchanged'}
    finally:
        runtime.close()


def test_mikan_detail_refreshes_when_html_generated_at_is_stale_despite_fresh_cache_ts(tmp_path: Path) -> None:
    import time

    from ab_monitor.integrations.legacy import build_runtime
    from mikan_parity_scenarios import DETAIL, Transport
    from test_modern_architecture import config_for

    runtime = build_runtime(config_for(tmp_path), compatibility=False)
    try:
        # 模拟评分回写把 SQLite 缓存 ts 刷成当前时间, 但 HTML generated_at 已超过 24h。
        runtime.repository.set_cache(
            'mikan_detail',
            '123',
            {
                'id': 123,
                'title': 'Stale Show',
                'groups': [{'id': 9, 'name': 'OldGroup', 'updated_text': '11/17/2026', 'rss_url': 'https://mikanani.me/RSS/Bangumi?bangumiId=123&subgroupid=9'}],
                'bangumi': {'id': None},
                'generated_at': '2020-01-01T00:00:00+00:00',
            },
            ts=time.time(),
        )
        transport = Transport([DETAIL.encode()])
        install_catalog_transport(runtime, transport)
        graph_for(runtime).clients.gate.interval = 0
        payload = graph_for(runtime).clients.catalog.detail(123, force_refresh=False)
        assert len(transport.calls) == 1
        assert payload['id'] == 123
        assert payload['title'] != 'Stale Show'
    finally:
        runtime.close()
